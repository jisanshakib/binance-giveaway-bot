"""Bot & Dispatcher initialization, middleware binding, and router registration."""

from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from blockchain.baw_service import BawWalletService
from blockchain.bsc_service import BSCService
from blockchain.crypto import SecretCipher
from bot.handlers import (
    giveaway_control,
    giveaway_create,
    owner,
    start,
    user_claim,
    wallet,
)
from bot.middlewares import AdminResolutionMiddleware
from config import Settings
from database.repository import GiveawayRepository
from utils.cache import BotCache


def create_bot_and_dispatcher(
    *,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    cipher: SecretCipher,
    cache: BotCache | None = None,
) -> tuple[Bot, Dispatcher]:
    """Instantiate configured aiogram Bot and Dispatcher with DI and middlewares."""
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dp = Dispatcher(storage=MemoryStorage())

    # Inject shared services into all handler signatures
    dp["settings"] = settings
    dp["repo"] = repo
    dp["bsc_service"] = bsc_service
    dp["baw_service"] = baw_service
    dp["cipher"] = cipher
    dp["cache"] = cache or repo.cache

    # Auto-resolve Owner/Admin & auto-bind @username -> telegram_user_id
    admin_mw = AdminResolutionMiddleware(repo)
    dp.message.outer_middleware(admin_mw)
    dp.callback_query.outer_middleware(admin_mw)

    # Register routers in clean priority order
    dp.include_router(start.router)
    dp.include_router(owner.router)
    dp.include_router(wallet.router)
    dp.include_router(giveaway_create.router)
    dp.include_router(giveaway_control.router)
    dp.include_router(user_claim.router)

    return bot, dp
