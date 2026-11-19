"""Encrypted storage of members' 360 Welfare / Polimi credentials (SQLite + Fernet)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


@dataclass
class Member:
    telegram_id: int
    name: str
    codice: str
    password: str
    secret: str
    profile: str | None = None  # chosen matricola, for accounts that have several


class Store:
    def __init__(self, db_path: Path, master_key: str):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = Fernet(master_key.encode())
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS members (
                telegram_id INTEGER PRIMARY KEY,
                name        TEXT NOT NULL,
                codice_enc  BLOB NOT NULL,
                password_enc BLOB NOT NULL,
                secret_enc  BLOB NOT NULL,
                updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(members)")}
        if "profile_enc" not in columns:  # added after the first release
            self._db.execute("ALTER TABLE members ADD COLUMN profile_enc BLOB")
        self._db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._db.commit()
        db_path.chmod(0o600)

    def get_setting(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._db.commit()

    def get_member_name(self, telegram_id: int) -> str | None:
        row = self._db.execute("SELECT name FROM members WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return row[0] if row else None

    def _enc(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode())

    def _dec(self, value: bytes) -> str:
        try:
            return self._fernet.decrypt(value).decode()
        except InvalidToken as exc:
            raise RuntimeError("Could not decrypt stored credentials: MASTER_KEY changed?") from exc

    def save(self, member: Member) -> None:
        self._db.execute(
            """
            INSERT INTO members (telegram_id, name, codice_enc, password_enc, secret_enc, profile_enc)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                name = excluded.name,
                codice_enc = excluded.codice_enc,
                password_enc = excluded.password_enc,
                secret_enc = excluded.secret_enc,
                -- re-registering keeps a previously chosen matricola
                profile_enc = COALESCE(excluded.profile_enc, members.profile_enc),
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                member.telegram_id,
                member.name,
                self._enc(member.codice),
                self._enc(member.password),
                self._enc(member.secret),
                self._enc(member.profile) if member.profile else None,
            ),
        )
        self._db.commit()

    def set_profile(self, telegram_id: int, profile: str) -> bool:
        cur = self._db.execute(
            "UPDATE members SET profile_enc = ?, updated_at = CURRENT_TIMESTAMP WHERE telegram_id = ?",
            (self._enc(profile), telegram_id),
        )
        self._db.commit()
        return cur.rowcount > 0

    def get(self, telegram_id: int) -> Member | None:
        return next((m for m in self.all() if m.telegram_id == telegram_id), None)

    def delete(self, telegram_id: int) -> bool:
        cur = self._db.execute("DELETE FROM members WHERE telegram_id = ?", (telegram_id,))
        self._db.commit()
        return cur.rowcount > 0

    def names(self) -> list[str]:
        return [row[0] for row in self._db.execute("SELECT name FROM members ORDER BY name COLLATE NOCASE")]

    def all(self) -> list[Member]:
        rows = self._db.execute(
            "SELECT telegram_id, name, codice_enc, password_enc, secret_enc, profile_enc"
            " FROM members ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [
            Member(tid, name, self._dec(c), self._dec(p), self._dec(s), self._dec(pr) if pr else None)
            for tid, name, c, p, s, pr in rows
        ]
