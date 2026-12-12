"""Настройки из переменных окружения."""
import os

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(f"Переменная {name} должна быть числом, а сейчас: {raw!r}")


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = _int("OWNER_ID")
CHANNEL_ID = _int("CHANNEL_ID")
RP_CHANNEL_ID = _int("RP_CHANNEL_ID")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "").strip()
MOD_CHAT_ID = _int("MOD_CHAT_ID")
MOD_TOPIC_ID = _int("MOD_TOPIC_ID")
DB_PATH = os.getenv("DB_PATH", "cottaven_bot.db")
LOG_DIR = os.getenv("LOG_DIR", "logs")
MAX_PENDING = _int("MAX_PENDING", 3)

MAX_MEDIA = 10
MAX_BUTTONS = 8

CHANNELS = {
    "main": ("🏛 Основной ТГК", CHANNEL_ID),
    "rp": ("📰 ТГК для РП новостей", RP_CHANNEL_ID),
}
