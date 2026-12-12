"""COTTAVEN RP: предложка и модерация постов. Точка входа."""
import asyncio
from html import escape

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import BotCommand, ErrorEvent

import admin
import author
import config
import db
import logs
import moderation


def build_dispatcher() -> Dispatcher:
    # events_isolation: действия одного пользователя идут по очереди (нет дублей и гонок альбома)
    dp = Dispatcher(storage=db.SQLiteStorage(), events_isolation=SimpleEventIsolation())
    dp.include_routers(admin.router, moderation.router, author.router)

    @dp.errors()
    async def on_error(event: ErrorEvent, bot: Bot):
        logs.logger.error("Необработанная ошибка", exc_info=event.exception)
        await logs.to_log_chat(bot, f"🔥 <b>Ошибка</b>\n<code>{escape(repr(event.exception))[:1000]}</code>")
        if event.update.callback_query:
            try:
                await event.update.callback_query.answer("Произошла ошибка, попробуйте ещё раз.", show_alert=True)
            except Exception:
                logs.logger.warning("Не удалось ответить на callback после ошибки")

    return dp


async def recover() -> None:
    """Заявки, прерванные перезапуском."""
    await db.execute("UPDATE submissions SET status='failed' WHERE status='sending'")
    await db.execute("UPDATE submissions SET status='stuck' WHERE status='publishing'")


async def main() -> None:
    if not config.BOT_TOKEN or not config.OWNER_ID:
        raise RuntimeError("Задайте переменные окружения BOT_TOKEN и OWNER_ID")
    logs.setup()
    await db.init()
    await recover()
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.delete_webhook(drop_pending_updates=False)
    await bot.set_my_commands([
        BotCommand(command="start", description="Предложить пост"),
        BotCommand(command="cancel", description="Отменить"),
    ])
    logs.logger.info("Бот запущен")
    await build_dispatcher().start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
