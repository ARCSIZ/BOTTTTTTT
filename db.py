"""SQLite: таблицы, миграция старой базы и хранилище состояний FSM."""
import json
from typing import Any, Dict, List, Optional

import aiosqlite
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY, username TEXT, full_name TEXT,
    added_by INTEGER, added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, author_id INTEGER NOT NULL,
    author_username TEXT, author_name TEXT, target_channel TEXT NOT NULL,
    text_content TEXT, entities_json TEXT, photos_json TEXT, buttons_json TEXT,
    status TEXT DEFAULT 'pending', mod_chat_id INTEGER, mod_topic_id INTEGER,
    mod_control_msg_id INTEGER, reviewer_id INTEGER, reviewer_name TEXT,
    reject_reason TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS bans (user_id INTEGER PRIMARY KEY, reason TEXT);
CREATE TABLE IF NOT EXISTS prompts (
    chat_id INTEGER, message_id INTEGER, admin_id INTEGER, sub_id INTEGER, kind TEXT,
    PRIMARY KEY (chat_id, message_id));
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    actor_id INTEGER, actor_name TEXT, action TEXT, sub_id INTEGER, details TEXT);
CREATE TABLE IF NOT EXISTS fsm (key TEXT PRIMARY KEY, state TEXT, data TEXT);
"""

# Колонки, которых не было в старой версии бота
NEW_COLUMNS = {"media_json": "TEXT", "parent_id": "INTEGER"}


async def execute(sql: str, args: tuple = ()) -> tuple[int, int]:
    """Возвращает (rowcount, lastrowid)."""
    async with aiosqlite.connect(config.DB_PATH) as db:
        cur = await db.execute(sql, args)
        await db.commit()
        return cur.rowcount, cur.lastrowid


async def fetch_all(sql: str, args: tuple = ()) -> List[Dict[str, Any]]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, args) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def fetch_one(sql: str, args: tuple = ()) -> Optional[Dict[str, Any]]:
    rows = await fetch_all(sql, args)
    return rows[0] if rows else None


async def init() -> None:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(SCHEMA)
        async with db.execute("PRAGMA table_info(submissions)") as cur:
            existing = {row[1] for row in await cur.fetchall()}
        for name, kind in NEW_COLUMNS.items():
            if name not in existing:
                await db.execute(f"ALTER TABLE submissions ADD COLUMN {name} {kind}")
        await db.commit()


async def is_admin(user_id: int) -> bool:
    if user_id == config.OWNER_ID:
        return True
    return await fetch_one("SELECT 1 FROM admins WHERE user_id=?", (user_id,)) is not None


async def get_setting(key: str) -> Optional[str]:
    row = await fetch_one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else None


async def set_setting(key: str, value: Any) -> None:
    await execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, str(value)))


async def destination(prefix: str, env_chat: int = 0, env_topic: int = 0) -> tuple[int, Optional[int]]:
    chat = await get_setting(f"{prefix}_chat_id")
    if chat:
        topic = int(await get_setting(f"{prefix}_topic_id") or 0)
        return int(chat), topic or None
    return env_chat, env_topic or None


async def get_submission(sub_id: int) -> Optional[Dict[str, Any]]:
    return await fetch_one("SELECT * FROM submissions WHERE id=?", (sub_id,))


async def set_status(sub_id: int, new: str, allowed: tuple, **fields: Any) -> bool:
    """Атомарная смена статуса: True только у того, кто успел первым."""
    sets = ", ".join(["status=?"] + [f"{k}=?" for k in fields])
    marks = ",".join("?" * len(allowed))
    count, _ = await execute(
        f"UPDATE submissions SET {sets} WHERE id=? AND status IN ({marks})",
        (new, *fields.values(), sub_id, *allowed),
    )
    return count == 1


class SQLiteStorage(BaseStorage):
    """Черновики переживают перезапуск бота."""

    @staticmethod
    def _key(k: StorageKey) -> str:
        return f"{k.bot_id}:{k.chat_id}:{k.user_id}:{k.thread_id}:{k.destiny}"

    async def set_state(self, key: StorageKey, state: Any = None) -> None:
        value = state.state if isinstance(state, State) else state
        await execute(
            "INSERT INTO fsm (key, state, data) VALUES (?, ?, '{}') "
            "ON CONFLICT(key) DO UPDATE SET state=excluded.state",
            (self._key(key), value),
        )

    async def get_state(self, key: StorageKey) -> Optional[str]:
        row = await fetch_one("SELECT state FROM fsm WHERE key=?", (self._key(key),))
        return row["state"] if row else None

    async def set_data(self, key: StorageKey, data: Dict[str, Any]) -> None:
        await execute(
            "INSERT INTO fsm (key, state, data) VALUES (?, NULL, ?) "
            "ON CONFLICT(key) DO UPDATE SET data=excluded.data",
            (self._key(key), json.dumps(dict(data), ensure_ascii=False)),
        )

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        row = await fetch_one("SELECT data FROM fsm WHERE key=?", (self._key(key),))
        return json.loads(row["data"] or "{}") if row else {}

    async def close(self) -> None:
        pass
