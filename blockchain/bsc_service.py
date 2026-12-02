"""Async Web3.py service for BSC Mainnet BEP20 USDT payouts, balance checks, receipt verification, and EIP-191/EIP-712 verification."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Any

from eth_account import Account
from eth_account.messages import encode_defunct, encode_typed_data
from web3 import AsyncHTTPProvider, AsyncWeb3
from web3.exceptions import TimeExhausted
from web3.middleware import ExtraDataToPOAMiddleware

from blockchain.baw_service import BawCLIError, BawWalletService, is_baw_bundle
from blockchain.constants import ERC20_MINIMAL_ABI
from blockchain.crypto import SecretCipher, constant_time_equals
from config import Settings

logger = logging.getLogger(__name__)

# keccak256("Transfer(address,address,uint256)")
ERC20_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


@dataclass(frozen=True)
class WalletBalanceReport:
    wallet_address: str
    usdt_balance: Decimal
    required_usdt: Decimal
    usdt_shortfall: Decimal
    bnb_balance: Decimal
    required_bnb: Decimal
    bnb_shortfall: Decimal
    gas_price_gwei: Decimal
    usdt_decimals: int
    slots_checked: int

    @property
    def is_usdt_sufficient(self) -> bool:
        return self.usdt_shortfall <= 0

    @property
    def is_bnb_sufficient(self) -> bool:
        return self.bnb_shortfall <= 0

    @property
    def is_sufficient(self) -> bool:
        return self.is_usdt_sufficient and self.is_bnb_sufficient


@dataclass(frozen=True)
class WalletVerificationResult:
    wallet_address: str
    chain_id: int
    usdt_contract: str
    usdt_decimals: int
    usdt_balance: Decimal
    bnb_balance: Decimal


@dataclass(frozen=True)
class PayoutResult:
    tx_hash: str
    bscscan_url: str
    sender_address: str
    recipient_address: str
    amount_usd: Decimal
    amount_wei: int
    nonce_used: int | None = None
    confirmed_on_chain: bool = True
    block_number: int | None = None
    transfer_log_verified: bool = False
    refreshed_encrypted_bundle: str | None = None


class PayoutBroadcastError(RuntimeError):
    """Raised when an on-chain payout fails before broadcast (safe to roll back reserved slot)."""


class PayoutRevertedError(RuntimeError):
    """Raised when a broadcasted BSC transaction reverted on-chain (receipt status == 0)."""

    def __init__(self, tx_hash: str, message: str) -> None:
        super().__init__(message)
        self.tx_hash = tx_hash


class BSCService:
    """High-security async BSC BEP20 USDT engine supporting @binance/agentic-wallet (baw) MPC + Web3 fallback."""

    def __init__(
        self,
        settings: Settings,
        cipher: SecretCipher,
        baw_service: BawWalletService | None = None,
    ) -> None:
        self._settings = settings
        self._cipher = cipher
        self._baw = baw_service
        self._rpc_urls: list[str] = [settings.bsc_rpc_url, *settings.bsc_fallback_rpc_urls]
        self._active_rpc_index = 0
        # Reuse one AsyncWeb3 client (and its underlying aiohttp connection pool) per RPC endpoint
        self._w3_pool: list[AsyncWeb3] = [self._build_web3(url) for url in self._rpc_urls]
        self._w3 = self._w3_pool[0]
        self._usdt_address = AsyncWeb3.to_checksum_address(settings.usdt_contract_address)
        self._cached_decimals: int | None = None

        # Per-wallet async lock & monotonic nonce tracker to eliminate concurrent nonce collisions
        self._wallet_locks: dict[str, asyncio.Lock] = {}
        self._last_nonces: dict[str, int] = {}

    def _build_web3(self, rpc_url: str) -> AsyncWeb3:
        w3 = AsyncWeb3(AsyncHTTPProvider(rpc_url, request_kwargs={"timeout": 20}))
        # BSC uses PoA consensus (Parlia) with >32-byte extraData headers
        w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        return w3

    def _rotate_rpc(self) -> None:
        if len(self._w3_pool) <= 1:
            return
        self._active_rpc_index = (self._active_rpc_index + 1) % len(self._w3_pool)
        new_url = self._rpc_urls[self._active_rpc_index]
        logger.warning("Switching BSC RPC endpoint to fallback: %s", new_url)
        self._w3 = self._w3_pool[self._active_rpc_index]

    def _get_wallet_lock(self, wallet_address: str) -> asyncio.Lock:
        key = wallet_address.lower()
        lock = self._wallet_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._wallet_locks[key] = lock
        return lock

    def _usdt_contract(self):
        return self._w3.eth.contract(address=self._usdt_address, abi=ERC20_MINIMAL_ABI)

    @staticmethod
    def to_checksum_address(address: str) -> str:
        return AsyncWeb3.to_checksum_address(address.strip())

    @staticmethod
    def derive_address_from_key(private_key: str) -> str:
        acct = Account.from_key(private_key)
        return AsyncWeb3.to_checksum_address(acct.address)

    @staticmethod
    def build_personal_sign_message(
        *,
        chain_id: int,
        admin_telegram_id: int,
        telegram_username: str,
        owner_wallet: str,
        agent_wallet: str,
        nonce: str,
        issued_at_unix: int,
        expires_at_unix: int,
    ) -> str:
        """Build the explicit, human-readable EIP-191 personal_sign authorization message.

        Includes admin_id, telegram_username, wallet addresses, chain_id, nonce, and timestamps
        so any wallet signature is cryptographically bound to this exact single-use session.
        """
        uname_display = f"@{telegram_username.lstrip('@').lower()}" if telegram_username else "N/A"
        issued_iso = datetime.fromtimestamp(int(issued_at_unix), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return (
            "Binance Web3 Giveaway Bot — Agent Wallet Authorization\n"
            f"Admin ID: {int(admin_telegram_id)}\n"
            f"Telegram Username: {uname_display}\n"
            f"Owner Wallet: {AsyncWeb3.to_checksum_address(owner_wallet)}\n"
            f"Agent Payout Wallet: {AsyncWeb3.to_checksum_address(agent_wallet)}\n"
            f"Network: BNB Smart Chain (Chain ID: {int(chain_id)})\n"
            f"Nonce: {nonce}\n"
            f"Timestamp: {issued_iso} ({int(issued_at_unix)})\n"
            f"Expires At: {int(expires_at_unix)}"
        )

    @staticmethod
    def build_eip712_payload(
        *,
        chain_id: int,
        admin_telegram_id: int,
        telegram_username: str,
        owner_wallet: str,
        agent_wallet: str,
        nonce: str,
        issued_at_unix: int,
        expires_at_unix: int,
    ) -> dict[str, Any]:
        """Build the EIP-712 typed data payload for wallets supporting eth_signTypedData_v4."""
        return {
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                ],
                "AgentWalletAuthorization": [
                    {"name": "telegramAdminId", "type": "uint256"},
                    {"name": "telegramUsername", "type": "string"},
                    {"name": "ownerWallet", "type": "address"},
                    {"name": "agentWallet", "type": "address"},
                    {"name": "nonce", "type": "string"},
                    {"name": "issuedAt", "type": "uint256"},
                    {"name": "expiresAt", "type": "uint256"},
                ],
            },
            "primaryType": "AgentWalletAuthorization",
            "domain": {
                "name": "Binance Web3 Giveaway Bot",
                "version": "1",
                "chainId": int(chain_id),
            },
            "message": {
                "telegramAdminId": int(admin_telegram_id),
                "telegramUsername": (telegram_username or "").lstrip("@").lower(),
                "ownerWallet": AsyncWeb3.to_checksum_address(owner_wallet),
                "agentWallet": AsyncWeb3.to_checksum_address(agent_wallet),
                "nonce": nonce,
                "issuedAt": int(issued_at_unix),
                "expiresAt": int(expires_at_unix),
            },
        }

    @classmethod
    def verify_wallet_authorization_signature(
        cls,
        *,
        chain_id: int,
        admin_telegram_id: int,
        telegram_username: str,
        owner_wallet: str,
        agent_wallet: str,
        nonce: str,
        issued_at_unix: int,
        expires_at_unix: int,
        signature: str,
        signature_type: str = "personal_sign",
    ) -> bool:
        """Verify EIP-191 personal_sign or EIP-712 signature against expected owner_wallet."""
        expected = AsyncWeb3.to_checksum_address(owner_wallet).lower()
        try:
            if signature_type == "eip712":
                typed_data = cls.build_eip712_payload(
                    chain_id=chain_id,
                    admin_telegram_id=admin_telegram_id,
                    telegram_username=telegram_username,
                    owner_wallet=owner_wallet,
                    agent_wallet=agent_wallet,
                    nonce=nonce,
                    issued_at_unix=issued_at_unix,
                    expires_at_unix=expires_at_unix,
                )
                signable = encode_typed_data(full_message=typed_data)
            else:
                msg = cls.build_personal_sign_message(
                    chain_id=chain_id,
                    admin_telegram_id=admin_telegram_id,
                    telegram_username=telegram_username,
                    owner_wallet=owner_wallet,
                    agent_wallet=agent_wallet,
                    nonce=nonce,
                    issued_at_unix=issued_at_unix,
                    expires_at_unix=expires_at_unix,
                )
                signable = encode_defunct(text=msg)

            recovered = Account.recover_message(signable, signature=signature)
            return constant_time_equals(recovered.lower(), expected)
        except Exception as exc:
            logger.warning("Wallet authorization signature verification failed: %s", exc)
            return False

    async def _call_with_failover(self, coro_factory):
        """Execute an async Web3 call, rotating across fallback BSC RPCs on failure."""
        last_exc: Exception | None = None
        for attempt in range(len(self._rpc_urls)):
            try:
                return await coro_factory()
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "BSC RPC call failed (attempt %d/%d): %s",
                    attempt + 1,
                    len(self._rpc_urls),
                    exc,
                )
                self._rotate_rpc()
        raise RuntimeError(f"All BSC RPC endpoints failed: {last_exc}") from last_exc

    async def get_usdt_decimals(self) -> int:
        """Verify BEP20 USDT token decimals dynamically via ERC20 decimals() function."""
        if self._cached_decimals is not None:
            return self._cached_decimals

        async def _fetch() -> int:
            contract = self._usdt_contract()
            dec = await contract.functions.decimals().call()
            return int(dec)

        decimals = await self._call_with_failover(_fetch)
        self._cached_decimals = decimals
        logger.info(
            "Verified BEP20 USDT contract %s decimals() = %d",
            self._usdt_address,
            decimals,
        )
        return decimals

    async def verify_wallet_on_bsc(self, wallet_address: str) -> WalletVerificationResult:
        """Verify live BSC chainId=56 RPC connectivity, BEP20 USDT contract, and live balances concurrently."""
        checksum = self.to_checksum_address(wallet_address)

        async def _fetch_chain_id() -> int:
            return int(await self._w3.eth.chain_id)

        chain_id, (usdt_balance, bnb_balance, decimals) = await asyncio.gather(
            self._call_with_failover(_fetch_chain_id),
            self.get_balances(checksum),
        )
        if chain_id != self._settings.bsc_chain_id:
            raise RuntimeError(
                f"RPC network mismatch: expected BSC Mainnet ({self._settings.bsc_chain_id}), got {chain_id}."
            )

        return WalletVerificationResult(
            wallet_address=checksum,
            chain_id=chain_id,
            usdt_contract=self._usdt_address,
            usdt_decimals=decimals,
            usdt_balance=usdt_balance,
            bnb_balance=bnb_balance,
        )

    async def get_balances(self, wallet_address: str) -> tuple[Decimal, Decimal, int]:
        """Return (usdt_balance, bnb_balance, usdt_decimals) for a BSC wallet."""
        checksum = self.to_checksum_address(wallet_address)
        decimals = await self.get_usdt_decimals()

        async def _fetch():
            contract = self._usdt_contract()
            raw_usdt, raw_bnb = await asyncio.gather(
                contract.functions.balanceOf(checksum).call(),
                self._w3.eth.get_balance(checksum),
            )
            return int(raw_usdt), int(raw_bnb)

        raw_usdt, raw_bnb = await self._call_with_failover(_fetch)
        usdt_balance = (Decimal(raw_usdt) / (Decimal(10) ** decimals)).quantize(
            Decimal("0.000001"), rounding=ROUND_DOWN
        )
        bnb_balance = (Decimal(raw_bnb) / (Decimal(10) ** 18)).quantize(
            Decimal("0.00000001"), rounding=ROUND_DOWN
        )
        return usdt_balance, bnb_balance, decimals

    async def check_wallet_readiness(
        self,
        *,
        wallet_address: str,
        required_usdt: Decimal,
        slots_count: int,
    ) -> WalletBalanceReport:
        """Check live BSC USDT, BNB, and gas price concurrently against required payout budget."""
        checksum = self.to_checksum_address(wallet_address)
        decimals = await self.get_usdt_decimals()

        async def _fetch_all() -> tuple[int, int, int]:
            contract = self._usdt_contract()
            raw_usdt, raw_bnb, raw_gas_price = await asyncio.gather(
                contract.functions.balanceOf(checksum).call(),
                self._w3.eth.get_balance(checksum),
                self._w3.eth.gas_price,
            )
            return int(raw_usdt), int(raw_bnb), int(raw_gas_price)

        raw_usdt, raw_bnb, gas_price_wei = await self._call_with_failover(_fetch_all)
        usdt_balance = (Decimal(raw_usdt) / (Decimal(10) ** decimals)).quantize(
            Decimal("0.000001"), rounding=ROUND_DOWN
        )
        bnb_balance = (Decimal(raw_bnb) / (Decimal(10) ** 18)).quantize(
            Decimal("0.00000001"), rounding=ROUND_DOWN
        )
        # Apply safety multiplier for BSC gas fluctuations
        effective_gas_price_wei = int(
            (Decimal(gas_price_wei) * self._settings.gas_price_buffer_multiplier).to_integral_value(
                rounding=ROUND_UP
            )
        )
        gas_price_gwei = (Decimal(gas_price_wei) / Decimal(10**9)).quantize(
            Decimal("0.01"), rounding=ROUND_UP
        )

        total_gas_wei = effective_gas_price_wei * self._settings.erc20_transfer_gas_limit * max(1, slots_count)
        required_bnb = (Decimal(total_gas_wei) / Decimal(10**18)).quantize(
            Decimal("0.000001"), rounding=ROUND_UP
        )

        usdt_shortfall = max(Decimal("0"), required_usdt - usdt_balance).quantize(
            Decimal("0.000001"), rounding=ROUND_UP
        )
        bnb_shortfall = max(Decimal("0"), required_bnb - bnb_balance).quantize(
            Decimal("0.000001"), rounding=ROUND_UP
        )

        return WalletBalanceReport(
            wallet_address=checksum,
            usdt_balance=usdt_balance,
            required_usdt=required_usdt,
            usdt_shortfall=usdt_shortfall,
            bnb_balance=bnb_balance,
            required_bnb=required_bnb,
            bnb_shortfall=bnb_shortfall,
            gas_price_gwei=gas_price_gwei,
            usdt_decimals=decimals,
            slots_checked=slots_count,
        )

    def encode_usdt_transfer_calldata(self, recipient_checksum: str, amount_wei: int) -> str:
        """Encode standard ERC-20 transfer(address,uint256) calldata for BEP20 USDT."""
        contract = self._usdt_contract()
        # web3.py v7 uses _encode_transaction_data() on ContractFunction
        fn = contract.functions.transfer(recipient_checksum, amount_wei)
        if hasattr(fn, "_encode_transaction_data"):
            data = fn._encode_transaction_data()
        else:
            data = contract.encode_abi("transfer", args=[recipient_checksum, amount_wei])
        return data if str(data).startswith("0x") else f"0x{data}"

    def _verify_erc20_transfer_log(
        self,
        receipt: Any,
        sender_checksum: str,
        recipient_checksum: str,
        expected_amount_wei: int,
    ) -> bool:
        """Verify on-chain ERC-20 Transfer(from, to, value) log from official BEP20 USDT contract."""
        usdt_lower = self._usdt_address.lower()
        sender_lower = sender_checksum.lower()
        recipient_lower = recipient_checksum.lower()
        total_transferred = 0

        for log in receipt.get("logs", []) or []:
            log_addr = str(log.get("address", "")).lower()
            if log_addr != usdt_lower:
                continue
            topics = log.get("topics") or []
            if len(topics) < 3:
                continue
            t0 = topics[0].hex() if hasattr(topics[0], "hex") else str(topics[0])
            if not t0.startswith("0x"):
                t0 = "0x" + t0
            if t0.lower() != ERC20_TRANSFER_TOPIC:
                continue

            t_from = topics[1].hex() if hasattr(topics[1], "hex") else str(topics[1])
            t_to = topics[2].hex() if hasattr(topics[2], "hex") else str(topics[2])
            from_addr = "0x" + t_from.replace("0x", "")[-40:].lower()
            to_addr = "0x" + t_to.replace("0x", "")[-40:].lower()
            if from_addr == sender_lower and to_addr == recipient_lower:
                raw_data = log.get("data", b"")
                data_hex = raw_data.hex() if hasattr(raw_data, "hex") else str(raw_data)
                total_transferred += int(data_hex, 16) if data_hex and data_hex != "0x" else 0

        return total_transferred == expected_amount_wei

    async def _wait_and_verify_receipt(
        self,
        *,
        tx_hash: str,
        sender_checksum: str,
        recipient_checksum: str,
        amount_wei: int,
    ) -> tuple[bool, int | None, bool]:
        """Poll BSC receipt and verify status == 1 + exact ERC-20 Transfer log."""
        confirmed_on_chain = False
        block_number: int | None = None
        transfer_log_verified = False
        try:
            receipt = await self._w3.eth.wait_for_transaction_receipt(
                tx_hash,
                timeout=self._settings.tx_receipt_timeout_seconds,
                poll_latency=0.75,
            )
            tx_status = int(receipt.get("status", 0))
            block_number = int(receipt.get("blockNumber")) if receipt.get("blockNumber") is not None else None
            if tx_status != 1:
                logger.error(
                    "BSC BEP20 USDT payout REVERTED on-chain: tx=%s block=%s",
                    tx_hash,
                    block_number,
                )
                raise PayoutRevertedError(
                    tx_hash=tx_hash,
                    message=f"Transaction reverted on-chain (tx={tx_hash}, status={tx_status}).",
                )
            confirmed_on_chain = True
            transfer_log_verified = self._verify_erc20_transfer_log(
                receipt, sender_checksum, recipient_checksum, amount_wei
            )
            if not transfer_log_verified:
                logger.error(
                    "BSC TX %s confirmed, but BEP20 USDT Transfer log did not match expected amount!",
                    tx_hash,
                )
                raise PayoutRevertedError(
                    tx_hash=tx_hash,
                    message=f"TX {tx_hash} confirmed, but exact USDT Transfer log was not emitted.",
                )
        except PayoutRevertedError:
            raise
        except TimeExhausted:
            logger.warning(
                "BSC receipt wait timed out after %ds for broadcast tx=%s (recording broadcast hash).",
                self._settings.tx_receipt_timeout_seconds,
                tx_hash,
            )
        except Exception as exc:
            logger.warning("Non-fatal receipt polling error for broadcast tx=%s: %s", tx_hash, exc)

        return confirmed_on_chain, block_number, transfer_log_verified

    async def send_usdt_payout(
        self,
        *,
        encrypted_agent_key: str,
        expected_sender_address: str,
        recipient_address: str,
        amount_usd: Decimal,
        admin_id: int | None = None,
    ) -> PayoutResult:
        """Execute a BEP20 USDT payout via @binance/agentic-wallet (baw) MPC or encrypted fallback key."""
        sender_checksum = self.to_checksum_address(expected_sender_address)
        recipient_checksum = self.to_checksum_address(recipient_address)
        decimals = await self.get_usdt_decimals()

        amount_wei = int(
            (Decimal(amount_usd) * (Decimal(10) ** decimals)).to_integral_value(rounding=ROUND_DOWN)
        )
        if amount_wei <= 0:
            raise PayoutBroadcastError("Calculated USDT payout amount in wei is zero.")

        # ------------------------------------------------------------------
        # PRIMARY ENGINE: @binance/agentic-wallet (baw) Keyless MPC Execution
        # ------------------------------------------------------------------
        if is_baw_bundle(encrypted_agent_key):
            if self._baw is None or not self._baw.is_available():
                raise PayoutBroadcastError(
                    "Binance Agentic Wallet CLI (@binance/agentic-wallet) is unavailable on this server."
                )
            if admin_id is None:
                raise PayoutBroadcastError("Missing admin_id for Binance Agentic Wallet session.")

            # 1 & 2. Verify Developer Mode + live session AND simulate ERC-20 transfer gas concurrently
            async def _estimate_gas_with_failover() -> int:
                last_exc: Exception | None = None
                for attempt in range(len(self._rpc_urls)):
                    try:
                        contract = self._usdt_contract()
                        return int(
                            await contract.functions.transfer(
                                recipient_checksum, amount_wei
                            ).estimate_gas({"from": sender_checksum})
                        )
                    except Exception as est_exc:
                        msg = str(est_exc).lower()
                        # Do not rotate RPC on true on-chain revert / insufficient funds errors
                        if any(
                            k in msg
                            for k in ("revert", "insufficient", "exceeds balance", "execution reverted")
                        ):
                            raise
                        last_exc = est_exc
                        logger.warning(
                            "BSC estimate_gas RPC error (attempt %d/%d): %s",
                            attempt + 1,
                            len(self._rpc_urls),
                            est_exc,
                        )
                        self._rotate_rpc()
                assert last_exc is not None
                raise last_exc

            try:
                connected, est_gas = await asyncio.gather(
                    self._baw.fetch_connected_wallet(
                        admin_id,
                        stored_bundle=encrypted_agent_key,
                        include_agent_id=False,
                    ),
                    _estimate_gas_with_failover(),
                )
            except BawCLIError as exc:
                raise PayoutBroadcastError(str(exc)) from exc
            except Exception as est_exc:
                raise PayoutBroadcastError(
                    f"BEP20 USDT transfer simulation failed (check USDT & BNB gas balance): {est_exc}"
                ) from est_exc

            if not constant_time_equals(connected.wallet_address.lower(), sender_checksum.lower()):
                raise PayoutBroadcastError(
                    "Connected Binance Agentic Wallet address does not match the registered admin payout wallet."
                )
            if connected.settings is not None:
                ready, reason = connected.settings.is_auto_payout_ready
                if not ready:
                    raise PayoutBroadcastError(reason)

            calldata = self.encode_usdt_transfer_calldata(recipient_checksum, amount_wei)

            # 3. Execute two-phase baw contract-call (preview -> execute)
            try:
                baw_res = await self._baw.execute_contract_call(
                    admin_id=admin_id,
                    stored_bundle=connected.encrypted_bundle,
                    wallet_address=sender_checksum,
                    to_contract=self._usdt_address,
                    input_data=calldata,
                    value_wei=0,
                    rpc_estimated_gas=est_gas,
                    fallback_gas_limit=max(100_000, self._settings.erc20_transfer_gas_limit),
                )
            except BawCLIError as exc:
                raise PayoutBroadcastError(str(exc)) from exc

            # 4. Verify on-chain BSC receipt & exact ERC-20 Transfer log
            confirmed_on_chain, block_number, log_verified = await self._wait_and_verify_receipt(
                tx_hash=baw_res.tx_hash,
                sender_checksum=sender_checksum,
                recipient_checksum=recipient_checksum,
                amount_wei=amount_wei,
            )
            bscscan_url = f"{self._settings.bscscan_base_url}/tx/{baw_res.tx_hash}"
            logger.info(
                "BEP20 USDT payout via baw MPC: $%s from %s -> %s | confirmed=%s | log_ok=%s | tx=%s",
                amount_usd,
                sender_checksum,
                recipient_checksum,
                confirmed_on_chain,
                log_verified,
                baw_res.tx_hash,
            )
            return PayoutResult(
                tx_hash=baw_res.tx_hash,
                bscscan_url=bscscan_url,
                sender_address=sender_checksum,
                recipient_address=recipient_checksum,
                amount_usd=amount_usd,
                amount_wei=amount_wei,
                nonce_used=None,
                confirmed_on_chain=confirmed_on_chain,
                block_number=block_number,
                transfer_log_verified=log_verified,
                refreshed_encrypted_bundle=baw_res.refreshed_encrypted_bundle or connected.encrypted_bundle,
            )

        # ------------------------------------------------------------------
        # FALLBACK ENGINE: Web3 Bridge AES-256 Encrypted Key Signing
        # ------------------------------------------------------------------
        wallet_lock = self._get_wallet_lock(sender_checksum)

        async with wallet_lock:
            private_key: str | None = None
            raw_tx: bytes | None = None
            try:
                private_key = self._cipher.decrypt(encrypted_agent_key)
                acct = Account.from_key(private_key)
                if not constant_time_equals(acct.address.lower(), sender_checksum.lower()):
                    raise PayoutBroadcastError(
                        "Decrypted agent key does not match the registered admin payout wallet."
                    )

                async def _prepare_chain_params():
                    pending_nonce, gas_price = await asyncio.gather(
                        self._w3.eth.get_transaction_count(sender_checksum, "pending"),
                        self._w3.eth.gas_price,
                    )
                    return int(pending_nonce), int(gas_price)

                pending_nonce, gas_price_wei = await self._call_with_failover(_prepare_chain_params)

                wallet_key = sender_checksum.lower()
                last_nonce = self._last_nonces.get(wallet_key)
                nonce = pending_nonce if last_nonce is None else max(pending_nonce, last_nonce + 1)

                buffered_gas_price = max(
                    gas_price_wei,
                    int(
                        (Decimal(gas_price_wei) * Decimal("1.10")).to_integral_value(
                            rounding=ROUND_UP
                        )
                    ),
                )

                contract = self._usdt_contract()
                try:
                    est_gas = await contract.functions.transfer(
                        recipient_checksum, amount_wei
                    ).estimate_gas({"from": sender_checksum})
                    gas_limit = max(self._settings.erc20_transfer_gas_limit, int(est_gas * 1.2))
                    gas_limit = min(gas_limit, 150_000)
                except Exception as est_exc:
                    raise PayoutBroadcastError(
                        f"Gas estimation failed (possible insufficient USDT/BNB balance): {est_exc}"
                    ) from est_exc

                tx_dict = await contract.functions.transfer(
                    recipient_checksum, amount_wei
                ).build_transaction(
                    {
                        "chainId": self._settings.bsc_chain_id,
                        "from": sender_checksum,
                        "nonce": nonce,
                        "gas": gas_limit,
                        "gasPrice": buffered_gas_price,
                    }
                )

                signed_tx = self._w3.eth.account.sign_transaction(tx_dict, private_key=private_key)
                raw_tx = getattr(signed_tx, "raw_transaction", None) or getattr(
                    signed_tx, "rawTransaction"
                )
            except PayoutBroadcastError:
                raise
            except Exception as exc:
                raise PayoutBroadcastError(f"Failed to prepare/sign BSC transaction: {exc}") from exc
            finally:
                private_key = None

            try:
                tx_hash_bytes = await self._w3.eth.send_raw_transaction(raw_tx)
                tx_hash = tx_hash_bytes.hex()
                if not tx_hash.startswith("0x"):
                    tx_hash = "0x" + tx_hash
                self._last_nonces[sender_checksum.lower()] = nonce
            except Exception as exc:
                self._last_nonces.pop(sender_checksum.lower(), None)
                raise PayoutBroadcastError(f"BSC transaction broadcast failed: {exc}") from exc

        confirmed_on_chain, block_number, log_verified = await self._wait_and_verify_receipt(
            tx_hash=tx_hash,
            sender_checksum=sender_checksum,
            recipient_checksum=recipient_checksum,
            amount_wei=amount_wei,
        )

        bscscan_url = f"{self._settings.bscscan_base_url}/tx/{tx_hash}"
        logger.info(
            "BEP20 USDT payout processed: $%s from %s -> %s | nonce=%d | confirmed=%s | tx=%s",
            amount_usd,
            sender_checksum,
            recipient_checksum,
            nonce,
            confirmed_on_chain,
            tx_hash,
        )
        return PayoutResult(
            tx_hash=tx_hash,
            bscscan_url=bscscan_url,
            sender_address=sender_checksum,
            recipient_address=recipient_checksum,
            amount_usd=amount_usd,
            amount_wei=amount_wei,
            nonce_used=nonce,
            confirmed_on_chain=confirmed_on_chain,
            block_number=block_number,
            transfer_log_verified=log_verified,
        )
