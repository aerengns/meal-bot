"""Who may use the bot.

A user is allowed if they are:
  - an admin (ADMIN_USER_IDS),
  - listed in ALLOWED_USER_IDS, or
  - a member of the linked group (set with /linkgroup or GROUP_CHAT_ID).

Membership is checked live with Telegram (getChatMember) and cached briefly.
"""

from __future__ import annotations

import enum
import logging
import time

from telegram import Bot
from telegram.constants import ChatMemberStatus
from telegram.error import BadRequest, Forbidden, TelegramError

from .config import Config
from .store import Store

log = logging.getLogger(__name__)

GROUP_SETTING = "group_chat_id"
CACHE_SECONDS = 60


class Membership(enum.Enum):
    MEMBER = "member"
    GONE = "gone"  # left or was removed: definitely not a member
    UNKNOWN = "unknown"  # no linked group, or Telegram couldn't tell us


_IN_GROUP = {ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.MEMBER}
_OUT_OF_GROUP = {ChatMemberStatus.LEFT, ChatMemberStatus.BANNED}


class Access:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self._cache: dict[int, float] = {}  # user id -> time membership was confirmed

    # -- linked group -------------------------------------------------------

    @property
    def group_id(self) -> int | None:
        if self.cfg.group_chat_id is not None:
            return self.cfg.group_chat_id
        stored = self.store.get_setting(GROUP_SETTING)
        return int(stored) if stored else None

    def link_group(self, chat_id: int) -> None:
        self.store.set_setting(GROUP_SETTING, str(chat_id))
        self._cache.clear()

    # -- checks -------------------------------------------------------------

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.cfg.admin_user_ids

    def is_listed(self, user_id: int) -> bool:
        """Allowed by configuration, independent of group membership."""
        return user_id in self.cfg.admin_user_ids or user_id in self.cfg.allowed_user_ids

    def forget(self, user_id: int) -> None:
        self._cache.pop(user_id, None)

    async def membership(self, bot: Bot, user_id: int) -> Membership:
        group = self.group_id
        if group is None:
            return Membership.UNKNOWN
        try:
            member = await bot.get_chat_member(group, user_id)
        except BadRequest as exc:
            message = str(exc).lower()
            # The user isn't (or is no longer) in the group. Careful: "chat not found"
            # means the bot lost access to the group, which says nothing about the user.
            if "chat not found" not in message and any(
                s in message for s in ("user not found", "member not found", "participant_id_invalid")
            ):
                return Membership.GONE
            log.warning("membership check failed for %s: %s", user_id, exc)
            return Membership.UNKNOWN
        except (Forbidden, TelegramError) as exc:
            log.warning("membership check failed for %s: %s", user_id, exc)
            return Membership.UNKNOWN

        if member.status in _IN_GROUP:
            return Membership.MEMBER
        if member.status == ChatMemberStatus.RESTRICTED:
            return Membership.MEMBER if getattr(member, "is_member", False) else Membership.GONE
        if member.status in _OUT_OF_GROUP:
            return Membership.GONE
        return Membership.UNKNOWN

    async def is_allowed(self, bot: Bot, user_id: int) -> bool:
        if self.is_listed(user_id):
            return True
        confirmed = self._cache.get(user_id)
        if confirmed and time.monotonic() - confirmed < CACHE_SECONDS:
            return True
        if await self.membership(bot, user_id) is Membership.MEMBER:
            self._cache[user_id] = time.monotonic()
            return True
        self.forget(user_id)
        return False
