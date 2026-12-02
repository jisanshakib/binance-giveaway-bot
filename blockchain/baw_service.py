"""Async Python wrapper for @binance/agentic-wallet (baw) CLI — Keyless MPC pairing, session persistence, and BSC contract execution.

Architecture ported & adapted from noyon-v2-main for Multi-Admin Telegram Giveaway Bot:
- Per-admin isolated HOME/USERPROFILE directories under BAW_SESSION_ROOT/admin_<id>/
- AES-256-GCM encrypted session bundle persistence in Supabase (survives Railway/Render redeploys)
- Real Binance App QR + Link pairing (`baw auth signin` -> background `baw auth verify`)
- Authoritative Developer Mode & daily quota inspection (`baw wallet settings`)
- Two-phase MPC keyless contract execution (`baw contract-call preview` -> `execute`) with per-admin lock
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from web3 import AsyncWeb3

from blockchain.crypto import SecretCipher

logger = logging.getLogger(__name__)

BAW_BUNDLE_PREFIX = "baw_bundle:"
EVM_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
TX_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")

TRANSIENT_NET_RE = re.compile(
    r"ETIMEDOUT|ECONNRESET|ECONNREFUSED|ENOTFOUND|EAI_AGAIN|fetch failed|"
    r"socket hang up|network error|tls|certificate|502|503|504|429|rate.?limit",
    re.IGNORECASE,
)
SESSION_EXPIRED_RE = re.compile(
    r"SESSION_EXPIRED|UNCONNECTED|TOKEN_EXPIRED|LOGIN_EXPIRED|INVALID_SESSION|"
    r"not.*logged|not.*signed.?in|please sign in|unauthorized",
    re.IGNORECASE,
)
OUT_OF_GAS_RE = re.compile(
    r"351805|ran out of gas|out of gas|increase the gas limit",
    re.IGNORECASE,
)

BAW_MIN_GAS_LIMIT = 21_000
BAW_SAFE_MAX_GAS = 2_500_000
PRIMARY_GAS_BUFFER = 1.25
RETRY_GAS_BUFFER = 1.50
RETRY_BUMP_FACTOR = 1.30


class BawCLIError(RuntimeError):
    """Error raised when invoking the @binance/agentic-wallet CLI."""

    def __init__(
        self,
        message: str,
        *,
        is_session_expired: bool = False,
        is_transient_network: bool = False,
        raw_detail: str = "",
    ) -> None:
        super().__init__(message)
        self.is_session_expired = is_session_expired
        self.is_transient_network = is_transient_network
        self.raw_detail = raw_detail


@dataclass(frozen=True)
class BawPairingSession:
    qr_code_id: str
    url_for_web: str
    expire_at_ms: int
    pairing_code: str | None = None
    wallet_address: str | None = None
    already_connected: bool = False


@dataclass(frozen=True)
class BawWalletSettings:
    dev_mode_enabled: bool | None
    dev_mode_expires_at: str | None
    dev_mode_expired: bool
    dev_mode_daily_limit: float
    dev_mode_quota_used: float | None
    dev_mode_balance_exceeded: bool
    daily_limit: float
    quota_used: float
    quota_left: float

    @property
    def is_auto_payout_ready(self) -> tuple[bool, str]:
        if self.dev_mode_enabled is False:
            return False, "Developer Mode is turned OFF in Binance Agentic Wallet."
        if self.dev_mode_expired:
            return False, "Developer Mode has expired in Binance Agentic Wallet."
        if self.dev_mode_balance_exceeded:
            return False, "Developer Mode balance cap is exceeded."
        if self.dev_mode_daily_limit > 0 and self.dev_mode_quota_used is not None:
            if self.dev_mode_quota_used >= self.dev_mode_daily_limit:
                return False, "Developer Mode daily limit reached."
        if self.daily_limit > 0 and self.quota_left <= 0:
            return False, "Daily wallet quota exhausted."
        return True, "Ready"


@dataclass(frozen=True)
class BawConnectedWallet:
    wallet_address: str
    agent_id_name: str | None
    settings: BawWalletSettings | None
    encrypted_bundle: str


@dataclass(frozen=True)
class BawExecResult:
    tx_hash: str
    request_id: str
    applied_gas_limit: int
    refreshed_encrypted_bundle: str | None = None


def is_baw_bundle(stored_credential: str | None) -> bool:
    """Return True if the admin's stored credential is an encrypted baw MPC session bundle."""
    return bool(stored_credential and stored_credential.startswith(BAW_BUNDLE_PREFIX))


def _unwrap(raw: Any) -> dict[str, Any]:
    """Unwrap Binance API envelopes: { data: {...} } or { result: {...} } or root dict."""
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("data"), dict):
        return raw["data"]
    if isinstance(raw.get("result"), dict):
        return raw["result"]
    return raw


def _parse_boolish(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "enabled", "yes"):
            return True
        if s in ("false", "0", "disabled", "no"):
            return False
    return None


def _to_float(val: Any, fallback: float = 0.0) -> float:
    try:
        num = float(val)
        return num if num == num and num not in (float("inf"), float("-inf")) else fallback
    except (TypeError, ValueError):
        return fallback


def _clamp_gas_limit(gas: float) -> int:
    return min(BAW_SAFE_MAX_GAS, max(BAW_MIN_GAS_LIMIT, int(gas) + (1 if gas % 1 else 0)))


def extract_bsc_address(raw: dict[str, Any]) -> str | None:
    """Extract EIP-55 checksummed BSC address from `baw wallet address --json` output."""
    payload = _unwrap(raw)
    addresses = payload.get("addresses")
    if isinstance(addresses, list):
        # First pass: explicit BSC / BNB Smart Chain match
        for entry in addresses:
            if not isinstance(entry, dict):
                continue
            chain = re.sub(r"\s+", "", str(entry.get("chain") or "")).upper()
            addr = str(entry.get("address") or "").strip()
            if chain in ("BSC", "BNB", "BNBCHAIN", "BNBSMARTCHAIN") and EVM_ADDR_RE.match(addr):
                return AsyncWeb3.to_checksum_address(addr.lower())
        # Second pass: any valid EVM address
        for entry in addresses:
            if not isinstance(entry, dict):
                continue
            addr = str(entry.get("address") or "").strip()
            if EVM_ADDR_RE.match(addr):
                return AsyncWeb3.to_checksum_address(addr.lower())

    for key in ("bsc", "bnb", "bnbChain", "address"):
        val = payload.get(key)
        if isinstance(val, str) and EVM_ADDR_RE.match(val.strip()):
            return AsyncWeb3.to_checksum_address(val.strip().lower())

    return None


def parse_baw_wallet_settings(raw: dict[str, Any]) -> BawWalletSettings:
    """Parse `baw wallet settings --json` into structured Developer Mode & quota flags."""
    p = _unwrap(raw)
    dev_obj = p.get("devMode") if isinstance(p.get("devMode"), dict) else None

    if dev_obj is not None:
        dev_enabled = _parse_boolish(
            dev_obj.get("enabled", dev_obj.get("isEnabled", dev_obj.get("status")))
        )
    elif "devMode" in p and p["devMode"] is None:
        dev_enabled = False
    else:
        dev_enabled = _parse_boolish(p.get("developerModeEnabled", p.get("devModeEnabled")))

    raw_exp = dev_obj.get("expiresAt") if dev_obj else None
    dev_expires_str = str(raw_exp) if raw_exp is not None else None
    dev_expired = False
    if dev_expires_str:
        try:
            if dev_expires_str.isdigit():
                ts_ms = int(dev_expires_str) * 1000 if len(dev_expires_str) <= 10 else int(dev_expires_str)
            else:
                dt = datetime.fromisoformat(dev_expires_str.replace("Z", "+00:00"))
                ts_ms = int(dt.timestamp() * 1000)
            if ts_ms > 0 and ts_ms < int(time.time() * 1000):
                dev_expired = True
        except Exception:
            pass

    dev_daily = _to_float(dev_obj.get("dailyLimit") if dev_obj else 0, 0.0)
    raw_dev_used = p.get("developerModeQuotaUsed")
    dev_used = None if raw_dev_used is None else _to_float(raw_dev_used, 0.0)
    dev_bal_exceeded = _parse_boolish(dev_obj.get("balanceExceeded") if dev_obj else None) is True

    daily_limit = _to_float(p.get("dailyLimit"), 0.0)
    quota_used = _to_float(p.get("quotaUsed"), 0.0)
    raw_quota_left = p.get("quotaLeft")
    quota_left = (
        _to_float(raw_quota_left, max(0.0, daily_limit - quota_used))
        if raw_quota_left is not None
        else max(0.0, daily_limit - quota_used)
    )

    return BawWalletSettings(
        dev_mode_enabled=dev_enabled,
        dev_mode_expires_at=dev_expires_str,
        dev_mode_expired=dev_expired,
        dev_mode_daily_limit=dev_daily,
        dev_mode_quota_used=dev_used,
        dev_mode_balance_exceeded=dev_bal_exceeded,
        daily_limit=daily_limit,
        quota_used=quota_used,
        quota_left=quota_left,
    )


class BawWalletService:
    """Manages isolated per-admin @binance/agentic-wallet (baw) MPC sessions & BSC execution."""

    def __init__(
        self,
        *,
        baw_bin_path: str,
        session_root: str,
        cipher: SecretCipher,
        node_bin: str = "node",
    ) -> None:
        self._baw_bin = baw_bin_path
        self._session_root = Path(session_root)
        self._cipher = cipher
        self._node_bin = shutil.which(node_bin) or node_bin

        # Per-admin execution mutex (prevents concurrent contract-call nonce races)
        self._exec_locks: dict[int, asyncio.Lock] = {}
        # Per-admin pairing generation nonce (invalidates stale background auth verify tasks)
        self._pairing_nonces: dict[int, int] = {}

    def is_available(self) -> bool:
        """Check whether Node.js and the @binance/agentic-wallet CLI binary are available."""
        node_ok = bool(shutil.which(self._node_bin) or Path(self._node_bin).is_file())
        bin_ok = bool(self._baw_bin and Path(self._baw_bin).is_file())
        return node_ok and bin_ok

    def _admin_session_dir(self, admin_id: int) -> Path:
        return self._session_root / f"admin_{int(admin_id)}"

    def _get_exec_lock(self, admin_id: int) -> asyncio.Lock:
        lock = self._exec_locks.get(admin_id)
        if lock is None:
            lock = asyncio.Lock()
            self._exec_locks[admin_id] = lock
        return lock

    def bump_pairing_nonce(self, admin_id: int) -> int:
        nxt = self._pairing_nonces.get(admin_id, 0) + 1
        self._pairing_nonces[admin_id] = nxt
        return nxt

    def current_pairing_nonce(self, admin_id: int) -> int:
        return self._pairing_nonces.get(admin_id, 0)

    # ------------------------------------------------------------------
    # Encrypted Session Bundle Persistence (Survives Railway/Render Redeploys)
    # ------------------------------------------------------------------
    @staticmethod
    def _list_files_recursive(root_dir: Path) -> list[Path]:
        if not root_dir.exists():
            return []
        files: list[Path] = []
        for path in sorted(root_dir.rglob("*")):
            if path.is_file():
                files.append(path)
                if len(files) >= 50:
                    break
        return files

    def export_encrypted_session_bundle(self, admin_id: int) -> str | None:
        """Snapshot the admin's isolated baw session directory and encrypt it with AES-256-GCM."""
        root_dir = self._admin_session_dir(admin_id)
        file_paths = self._list_files_recursive(root_dir)
        if not file_paths:
            return None

        files_map: dict[str, str] = {}
        total_bytes = 0
        for fp in file_paths:
            data = fp.read_bytes()
            total_bytes += len(data)
            if total_bytes > 512 * 1024:
                break
            rel_posix = fp.relative_to(root_dir).as_posix()
            files_map[rel_posix] = base64.b64encode(data).decode("ascii")

        if not files_map:
            return None

        bundle_json = json.dumps({"v": 1, "savedAt": int(time.time() * 1000), "files": files_map})
        encrypted = self._cipher.encrypt(bundle_json)
        return f"{BAW_BUNDLE_PREFIX}{encrypted}"

    def restore_session_from_encrypted_bundle(
        self,
        admin_id: int,
        stored_bundle: str | None,
        *,
        force: bool = False,
    ) -> bool:
        """Restore an admin's baw session files from Supabase onto local disk safely."""
        if not is_baw_bundle(stored_bundle):
            return False

        root_dir = self._admin_session_dir(admin_id)
        if not force and self._list_files_recursive(root_dir):
            return False  # Already present on disk

        try:
            encrypted_payload = stored_bundle[len(BAW_BUNDLE_PREFIX) :]  # type: ignore[index]
            raw_json = self._cipher.decrypt(encrypted_payload)
            parsed = json.loads(raw_json)
            files_map = parsed.get("files") if isinstance(parsed, dict) else None
            if not isinstance(files_map, dict):
                return False

            root_dir.mkdir(parents=True, exist_ok=True)
            resolved_root = root_dir.resolve()
            restored = 0

            for rel_posix, b64_content in files_map.items():
                if (
                    not isinstance(rel_posix, str)
                    or not isinstance(b64_content, str)
                    or not rel_posix
                    or ".." in rel_posix
                    or rel_posix.startswith("/")
                ):
                    continue
                target = (resolved_root / Path(*rel_posix.split("/"))).resolve()
                try:
                    target.relative_to(resolved_root)
                except ValueError:
                    continue  # Prevent path traversal

                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(base64.b64decode(b64_content))
                try:
                    os.chmod(target, 0o600)
                except OSError:
                    pass
                restored += 1

            if restored > 0:
                logger.info("Restored %d baw session file(s) for admin_id=%s", restored, admin_id)
                return True
            return False
        except Exception as exc:
            logger.warning("Failed to restore baw session bundle for admin_id=%s: %s", admin_id, exc)
            return False

    # ------------------------------------------------------------------
    # Core Async CLI Runner
    # ------------------------------------------------------------------
    async def call_baw(
        self,
        args: list[str],
        *,
        admin_id: int,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        """Run `node <BAW_BIN> <args...> --json` with per-admin HOME isolation."""
        if not self.is_available():
            raise BawCLIError(
                f"@binance/agentic-wallet CLI not found (node={self._node_bin}, bin={self._baw_bin})."
            )

        session_dir = self._admin_session_dir(admin_id)
        session_dir.mkdir(parents=True, exist_ok=True)

        env = os.environ.copy()
        env["HOME"] = str(session_dir)
        env["USERPROFILE"] = str(session_dir)

        proc = await asyncio.create_subprocess_exec(
            self._node_bin,
            self._baw_bin,
            *args,
            "--json",
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.CancelledError:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise
        except asyncio.TimeoutError as exc:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                proc.kill()
            raise BawCLIError(
                f"baw [{' '.join(args)}] timed out after {int(timeout_sec)}s",
                is_transient_network=True,
            ) from exc

        stdout = stdout_b.decode("utf-8", errors="replace").strip()
        stderr = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            detail = stderr or stdout
            is_transient = bool(TRANSIENT_NET_RE.search(detail))
            is_expired = (not is_transient) and bool(SESSION_EXPIRED_RE.search(detail))
            short_detail = re.sub(r"\s+", " ", detail)[:260]
            msg = (
                f"SESSION_EXPIRED: Binance Agentic Wallet session expired ({short_detail or 'not signed in'})"
                if is_expired
                else f"baw error ({proc.returncode}): {short_detail}"
            )
            raise BawCLIError(
                msg,
                is_session_expired=is_expired,
                is_transient_network=is_transient,
                raw_detail=short_detail,
            )

        try:
            parsed = json.loads(stdout)
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except json.JSONDecodeError:
            # Handle optional CLI banner lines emitted before the JSON payload
            start = stdout.find("{")
            end = stdout.rfind("}")
            if start >= 0 and end > start:
                try:
                    parsed = json.loads(stdout[start : end + 1])
                    return parsed if isinstance(parsed, dict) else {"data": parsed}
                except json.JSONDecodeError:
                    pass
            raise BawCLIError(f"baw returned non-JSON output: {stdout[:200]}")

    # ------------------------------------------------------------------
    # Pairing & Wallet Status
    # ------------------------------------------------------------------
    async def fetch_connected_wallet(
        self,
        admin_id: int,
        *,
        stored_bundle: str | None = None,
        include_agent_id: bool = True,
    ) -> BawConnectedWallet:
        """Query `baw wallet address`, optional `agent-id`, and `settings` concurrently, then snapshot bundle."""
        if stored_bundle:
            self.restore_session_from_encrypted_bundle(admin_id, stored_bundle, force=False)

        last_err: BawCLIError | None = None
        addr_raw: dict[str, Any] = {}
        for attempt in range(1, 3):
            try:
                addr_raw = await self.call_baw(["wallet", "address"], admin_id=admin_id, timeout_sec=15.0)
                last_err = None
                break
            except BawCLIError as exc:
                last_err = exc
                if attempt == 1 and exc.is_session_expired and stored_bundle:
                    self.restore_session_from_encrypted_bundle(admin_id, stored_bundle, force=True)
                    await asyncio.sleep(1.0)
                else:
                    raise

        if last_err:
            raise last_err

        wallet_address = extract_bsc_address(addr_raw)
        if not wallet_address:
            raise BawCLIError("Connected to Binance Agentic Wallet, but no BSC address was returned.")

        # Fetch optional agent-id (skipped on hot payout path) and Developer Mode settings concurrently
        async def _get_agent_id() -> str | None:
            if not include_agent_id:
                return None
            try:
                agent_raw = await self.call_baw(["wallet", "agent-id"], admin_id=admin_id, timeout_sec=10.0)
                ap = _unwrap(agent_raw)
                if ap.get("claimed") is not False:
                    cand = ap.get("agentId") or ap.get("agent_id") or ap.get("name")
                    if isinstance(cand, str) and cand.strip():
                        return cand.strip()
            except Exception:
                pass
            return None

        async def _get_settings() -> BawWalletSettings | None:
            try:
                settings_raw = await self.call_baw(["wallet", "settings"], admin_id=admin_id, timeout_sec=15.0)
                return parse_baw_wallet_settings(settings_raw)
            except BawCLIError as exc:
                if exc.is_session_expired:
                    raise
                logger.warning("baw wallet settings check failed for admin_id=%s: %s", admin_id, exc)
                return None

        agent_id_name, wallet_settings = await asyncio.gather(_get_agent_id(), _get_settings())

        bundle = await asyncio.to_thread(self.export_encrypted_session_bundle, admin_id)
        if not bundle:
            raise BawCLIError("Could not snapshot baw session bundle after pairing.")

        return BawConnectedWallet(
            wallet_address=wallet_address,
            agent_id_name=agent_id_name,
            settings=wallet_settings,
            encrypted_bundle=bundle,
        )

    async def start_admin_pairing(
        self,
        admin_id: int,
        *,
        stored_bundle: str | None = None,
        force_new: bool = False,
    ) -> BawPairingSession:
        """Start real `baw auth signin --json` pairing for an admin."""
        if force_new:
            await self.signout_admin(admin_id)
        elif stored_bundle:
            self.restore_session_from_encrypted_bundle(admin_id, stored_bundle, force=False)

        raw = await self.call_baw(["auth", "signin"], admin_id=admin_id, timeout_sec=20.0)
        payload = _unwrap(raw)

        if raw.get("status") == "ALREADY_CONNECTED" or payload.get("status") == "ALREADY_CONNECTED":
            connected = await self.fetch_connected_wallet(admin_id, stored_bundle=stored_bundle)
            return BawPairingSession(
                qr_code_id="",
                url_for_web="",
                expire_at_ms=int(time.time() * 1000) + 86_400_000,
                wallet_address=connected.wallet_address,
                already_connected=True,
            )

        qr_code_id = str(payload.get("qrCodeId") or payload.get("qrCode") or payload.get("id") or "").strip()
        url_for_web = str(
            payload.get("urlForWeb") or payload.get("qrCodeUrl") or payload.get("url") or payload.get("link") or ""
        ).strip()
        expire_at_ms = int(
            payload.get("expireAt")
            or payload.get("expiry")
            or payload.get("expiresAt")
            or (int(time.time() * 1000) + 300_000)
        )
        pairing_code_raw = payload.get("pairingCode")
        pairing_code = str(pairing_code_raw).strip() if pairing_code_raw is not None else None

        if not qr_code_id or not url_for_web:
            raise BawCLIError(
                f"baw auth signin returned unexpected payload keys: {list(payload.keys())}"
            )

        return BawPairingSession(
            qr_code_id=qr_code_id,
            url_for_web=url_for_web,
            expire_at_ms=expire_at_ms,
            pairing_code=pairing_code,
            already_connected=False,
        )

    async def verify_pairing(
        self,
        admin_id: int,
        qr_code_id: str,
        pairing_nonce: int,
    ) -> BawConnectedWallet | None:
        """Wait for user approval in Binance App (`baw auth verify`), then fetch & snapshot wallet."""
        await self.call_baw(
            ["auth", "verify", "--qrCodeId", qr_code_id],
            admin_id=admin_id,
            timeout_sec=310.0,
        )
        if self.current_pairing_nonce(admin_id) != pairing_nonce:
            return None  # Superseded or cancelled

        connected = await self.fetch_connected_wallet(admin_id)
        if self.current_pairing_nonce(admin_id) != pairing_nonce:
            return None
        return connected

    async def cancel_admin_pairing(
        self,
        admin_id: int,
        *,
        clear_unpaired_session: bool = False,
    ) -> None:
        """Immediately expire/invalidate any active pairing code & session for this admin."""
        self.bump_pairing_nonce(admin_id)
        if clear_unpaired_session:
            await self.signout_admin(admin_id)

    async def signout_admin(self, admin_id: int) -> None:
        """Invalidate pending pairing, call `baw auth signout`, and wipe local admin session dir."""
        self.bump_pairing_nonce(admin_id)
        if self.is_available():
            try:
                await self.call_baw(["auth", "signout"], admin_id=admin_id, timeout_sec=10.0)
            except Exception:
                pass
        session_dir = self._admin_session_dir(admin_id)
        try:
            shutil.rmtree(session_dir, ignore_errors=True)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Two-Phase MPC Keyless Contract Call (Preview -> Execute)
    # ------------------------------------------------------------------
    async def execute_contract_call(
        self,
        *,
        admin_id: int,
        stored_bundle: str,
        wallet_address: str,
        to_contract: str,
        input_data: str,
        value_wei: int = 0,
        rpc_estimated_gas: int | None = None,
        fallback_gas_limit: int = 100_000,
    ) -> BawExecResult:
        """Execute a BSC Chain ID 56 contract call via admin's Binance Agentic Wallet (MPC keyless)."""
        from_checksum = AsyncWeb3.to_checksum_address(wallet_address.strip())
        to_checksum = AsyncWeb3.to_checksum_address(to_contract.strip())
        primary_gas = _clamp_gas_limit(
            (rpc_estimated_gas * PRIMARY_GAS_BUFFER) if rpc_estimated_gas else fallback_gas_limit
        )

        lock = self._get_exec_lock(admin_id)
        async with lock:
            # Ensure session is restored on disk (handles Railway/Render ephemeral container restarts)
            self.restore_session_from_encrypted_bundle(admin_id, stored_bundle, force=False)

            async def _run_preview(gas_limit: int) -> dict[str, Any]:
                return await self.call_baw(
                    [
                        "contract-call",
                        "preview",
                        "--binanceChainId",
                        "56",
                        "--from",
                        from_checksum,
                        "--to",
                        to_checksum,
                        "--value",
                        str(value_wei),
                        "--inputData",
                        input_data,
                        "--gasLimit",
                        str(gas_limit),
                    ],
                    admin_id=admin_id,
                    timeout_sec=30.0,
                )

            applied_gas = primary_gas
            try:
                preview_raw = await _run_preview(applied_gas)
            except BawCLIError as exc:
                if exc.is_session_expired:
                    # Force-restore from Supabase bundle once in case local dir was stale
                    if self.restore_session_from_encrypted_bundle(admin_id, stored_bundle, force=True):
                        preview_raw = await _run_preview(applied_gas)
                    else:
                        raise
                elif OUT_OF_GAS_RE.search(str(exc)):
                    rpc_higher = (rpc_estimated_gas * RETRY_GAS_BUFFER) if rpc_estimated_gas else 0
                    bumped = applied_gas * RETRY_BUMP_FACTOR
                    applied_gas = _clamp_gas_limit(max(rpc_higher, bumped))
                    logger.warning(
                        "baw preview out-of-gas (351805) for admin_id=%s — retrying with gasLimit=%d",
                        admin_id,
                        applied_gas,
                    )
                    preview_raw = await _run_preview(applied_gas)
                else:
                    raise

            preview_payload = _unwrap(preview_raw)
            request_id = str(
                preview_payload.get("requestId") or preview_payload.get("request_id") or ""
            ).strip()
            if not request_id:
                raise BawCLIError(
                    f"baw contract-call preview returned no requestId: {str(preview_raw)[:200]}"
                )

            # Phase 2: Execute via Binance MPC signer
            exec_raw = await self.call_baw(
                ["contract-call", "execute", "--requestId", request_id],
                admin_id=admin_id,
                timeout_sec=60.0,
            )
            exec_payload = _unwrap(exec_raw)

            if str(exec_payload.get("status") or "").upper() == "PENDING_CONFIRMATION":
                raise BawCLIError(
                    "Developer Mode confirmation required in Binance App (status=PENDING_CONFIRMATION). "
                    "Enable Developer Mode and check your daily cap in Binance Agentic Wallet."
                )

            tx_hash = str(
                exec_payload.get("txHash")
                or exec_payload.get("transactionHash")
                or exec_payload.get("tx_hash")
                or ""
            ).strip()
            if not TX_HASH_RE.match(tx_hash):
                raise BawCLIError(
                    f"baw contract-call execute returned invalid txHash: {str(exec_raw)[:200]}"
                )

            # Re-snapshot session bundle so refreshed Binance auth tokens persist in Supabase
            refreshed_bundle = self.export_encrypted_session_bundle(admin_id)
            logger.info(
                "baw MPC contract-call executed: admin_id=%s requestId=%s tx=%s gas=%d",
                admin_id,
                request_id,
                tx_hash,
                applied_gas,
            )
            return BawExecResult(
                tx_hash=tx_hash,
                request_id=request_id,
                applied_gas_limit=applied_gas,
                refreshed_encrypted_bundle=refreshed_bundle,
            )
