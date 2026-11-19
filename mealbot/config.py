"""Settings read from environment variables (or a .env file in the project folder)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    bot_token: str
    master_key: str
    admin_user_ids: frozenset[int]
    allowed_user_ids: frozenset[int]
    group_chat_id: int | None
    db_path: Path
    debug_dir: Path | None
    token_message_ttl: int


def _int_set(raw: str) -> frozenset[int]:
    return frozenset(int(x) for x in raw.replace(" ", "").split(",") if x)


def load_config(require_bot: bool = True) -> Config:
    load_dotenv(PROJECT_DIR / ".env")

    bot_token = os.getenv("BOT_TOKEN", "")
    master_key = os.getenv("MASTER_KEY", "")
    if require_bot and not bot_token:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and fill it in.")
    if require_bot and not master_key:
        raise SystemExit("MASTER_KEY is missing. Generate one with: python -m mealbot.genkey")

    data_dir = PROJECT_DIR / "data"
    debug = os.getenv("DEBUG", "0").lower() in {"1", "true", "yes"}

    group = os.getenv("GROUP_CHAT_ID", "").strip()

    return Config(
        bot_token=bot_token,
        master_key=master_key,
        admin_user_ids=_int_set(os.getenv("ADMIN_USER_IDS", "")),
        allowed_user_ids=_int_set(os.getenv("ALLOWED_USER_IDS", "")),
        group_chat_id=int(group) if group else None,
        db_path=Path(os.getenv("DB_PATH", data_dir / "mealbot.db")),
        debug_dir=data_dir / "debug" if debug else None,
        token_message_ttl=int(os.getenv("TOKEN_MESSAGE_TTL", "0")),
    )
