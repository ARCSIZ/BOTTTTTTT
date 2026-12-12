"""Логи: консоль, файл с ротацией, журнал в базе и лог-топик в Telegram."""
import logging
import os
from html import escape
from logging.handlers import RotatingFileHandler
from typing import Optional

from aiogram import Bot

import config
import db

logger = logging.getLogger("cottaven")
LOG_FILE = os.path.join(config.LOG_DIR, "bot.log")


def setup() -> None:
    os.makedirs(config.LOG_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(LOG_FILE, maxBytes=5_000_000, backupCount=5, encoding="utf-8"),
        ],
    )


async def to_log_chat(bot: Bot, text: str) -> None:
    chat_id, topic_id = await db.destination("log")
    if not chat_id:
        return
    try:
        await bot.send_message(chat_id, text[:4000], message_thread_id=topic_id)
    except Exception:
        logger.exception("Не удалось отправить сообщение в лог-чат")


async def audit(bot: Bot, actor, action: str, sub_id: Optional[int] = None, details: str = "") -> None:
    logger.info("%s | user=%s | sub=%s | %s", action, actor.id, sub_id, details)
    await db.execute(
        "INSERT INTO actions (actor_id, actor_name, action, sub_id, details) VALUES (?,?,?,?,?)",
        (actor.id, actor.full_name, action, sub_id, details),
    )
    line = f"🧾 <b>{escape(action)}</b>"
    if sub_id:
        line += f" #{sub_id}"
    line += f"\n👤 {escape(actor.full_name)} [<code>{actor.id}</code>]"
    if details:
        line += f"\n{escape(details[:1000])}"
    await to_log_chat(bot, line)
