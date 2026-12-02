"""FSM states for Admin Management, 6-Step Giveaway Creation, Live Editing, and User Claims."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class OwnerManageStates(StatesGroup):
    waiting_add_admin_username = State()


class AdminBannerStates(StatesGroup):
    waiting_banner_url = State()


class WalletConnectStates(StatesGroup):
    waiting_pairing = State()


class GiveawayCreateStates(StatesGroup):
    waiting_channels = State()
    waiting_mode = State()
    waiting_fcfs_slots = State()
    waiting_priority_usernames = State()
    waiting_reward_amount = State()
    waiting_balance_check = State()


class GiveawayEditStates(StatesGroup):
    waiting_extra_slots = State()
    waiting_recheck_slots = State()
    waiting_extra_usernames = State()
    waiting_recheck_usernames = State()


class UserClaimStates(StatesGroup):
    waiting_wallet_address = State()
