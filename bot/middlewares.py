"""Middleware to resolve Owner/Admin identity and auto-bind @username -> telegram_user_id."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from database.repository import GiveawayRepository


class AdminResolutionMiddleware(BaseMiddleware):
    """Automatically injects `admin` (Admin | None) into handler kwargs and auto-binds pending admins."""

    def __init__(self, repo: GiveawayRepository) -> None:
        self._repo = repo

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user

        if user is not None:
            admin = await self._repo.resolve_admin(user.id, user.username)
            data["admin"] = admin
        else:
            data["admin"] = None

        return await handler(event, data)
