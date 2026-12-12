"""Карточки заявок, решения модераторов и вердикты в топик."""
import logging
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import CallbackQuery, Message, ReplyParameters

import config
import db
import keyboards as k
import logs
import posting

logger = logging.getLogger("cottaven.moderation")
router = Router()
OPEN = ("pending", "hold")


def author_line(sub: dict) -> str:
    uname = f"@{sub['author_username']}" if sub["author_username"] else "без username"
    return f"{escape(sub['author_name'] or '—')} ({uname}) [<code>{sub['author_id']}</code>]"


def card_text(sub: dict, status: str) -> str:
    content = posting.content_of(sub)
    parent = f" (доработка #{sub['parent_id']})" if sub.get("parent_id") else ""
    return (
        f"📥 <b>ЗАЯВКА #{sub['id']}</b>{parent}\n"
        f"🎯 {config.CHANNELS[sub['target_channel']][0]}\n"
        f"👤 {author_line(sub)}\n"
        f"🖼 Медиа: {len(content['media'])} | 🔘 Кнопок: {len(content['buttons'])}\n\n"
        f"{status}"
    )


async def send_to_moderators(bot: Bot, sub: dict) -> None:
    topic = sub["mod_topic_id"] or None
    try:
        post_ids = await posting.deliver(bot, sub["mod_chat_id"], posting.content_of(sub), topic)
    except posting.DeliveryError as error:
        await posting.rollback(bot, sub["mod_chat_id"], error.sent)
        raise
    try:
        card = await bot.send_message(
            sub["mod_chat_id"], card_text(sub, "⏳ Ожидает решения"),
            message_thread_id=topic, reply_markup=k.moderation(sub["id"]),
            reply_parameters=ReplyParameters(message_id=post_ids[0], allow_sending_without_reply=True))
    except Exception:
        await posting.rollback(bot, sub["mod_chat_id"], post_ids)
        raise
    await db.set_status(sub["id"], "pending", ("sending",), mod_control_msg_id=card.message_id)


async def update_card(bot: Bot, sub_id: int, status: str, markup=None) -> None:
    sub = await db.get_submission(sub_id)
    try:
        await bot.edit_message_text(
            card_text(sub, status), chat_id=sub["mod_chat_id"],
            message_id=sub["mod_control_msg_id"], reply_markup=markup)
    except Exception as error:
        logger.warning("Карточка #%s не обновлена: %s", sub_id, error)


async def verdict(bot: Bot, sub: dict, text: str) -> None:
    """Отдельное сообщение в топик заявки, чтобы все видели решение."""
    try:
        await bot.send_message(
            sub["mod_chat_id"], text, message_thread_id=sub["mod_topic_id"] or None,
            reply_parameters=ReplyParameters(
                message_id=sub["mod_control_msg_id"], allow_sending_without_reply=True))
    except Exception:
        logger.exception("Вердикт по заявке #%s не отправлен в топик", sub["id"])


async def notify_author(bot: Bot, sub: dict, text: str, markup=None) -> bool:
    try:
        await bot.send_message(sub["author_id"], text, reply_markup=markup)
        return True
    except Exception as error:
        logger.warning("Автор заявки #%s не уведомлён: %s", sub["id"], error)
        return False


async def finish(bot: Bot, actor, sub_id: int, headline: str, action: str,
                 author_text: str, reason: str = "", author_markup=None) -> None:
    sub = await db.get_submission(sub_id)
    who = f"{escape(actor.full_name)} [<code>{actor.id}</code>]"
    extra = f"\n📝 {escape(reason)}" if reason else ""
    await update_card(bot, sub_id, f"{headline}\n🛡 {who}{extra}")
    delivered = await notify_author(bot, sub, author_text, author_markup)
    warn = "" if delivered else "\n⚠️ Автор не получил уведомление (возможно, заблокировал бота)."
    await verdict(bot, sub, f"{headline} <b>#{sub_id}</b>\n🛡 {who}{extra}{warn}")
    await logs.audit(bot, actor, action, sub_id, reason)


async def reject(bot: Bot, actor, sub_id: int, reason: str) -> bool:
    if not await db.set_status(sub_id, "rejected", OPEN, reviewer_id=actor.id,
                               reviewer_name=actor.full_name, reject_reason=reason):
        return False
    comment = f"\n💬 {escape(reason)}" if reason else ""
    await finish(bot, actor, sub_id, "❌ Отклонена", "Отклонение",
                 f"😔 Ваш пост #{sub_id} отклонён.{comment}", reason)
    return True


async def revision(bot: Bot, actor, sub_id: int, comment: str) -> bool:
    if not await db.set_status(sub_id, "revision", OPEN, reviewer_id=actor.id,
                               reviewer_name=actor.full_name, reject_reason=comment):
        return False
    await finish(bot, actor, sub_id, "✏️ Отправлена на доработку", "На доработку",
                 f"✏️ Пост #{sub_id} нужно доработать:\n{escape(comment)}", comment,
                 k.kb([k.b("✏️ Исправить", f"fix:{sub_id}", "primary")]))
    return True


async def publish(bot: Bot, actor, sub_id: int) -> str:
    if not await db.set_status(sub_id, "publishing", OPEN,
                               reviewer_id=actor.id, reviewer_name=actor.full_name):
        return "Заявку уже обрабатывает другой администратор."
    sub = await db.get_submission(sub_id)
    label, channel_id = config.CHANNELS[sub["target_channel"]]
    failure = None
    try:
        if not channel_id:
            raise ValueError("ID канала не задан в переменных окружения")
        await posting.deliver(bot, channel_id, posting.content_of(sub))
    except posting.DeliveryError as error:
        cleaned = await posting.rollback(bot, channel_id, error.sent)
        # При обрыве сети неизвестно, дошло ли сообщение: повторять вслепую нельзя
        safe = cleaned and not isinstance(error.original, TelegramNetworkError)
        failure = (safe, str(error.original))
    except ValueError as error:
        failure = (True, str(error))

    if failure:
        safe, message = failure
        await db.set_status(sub_id, "pending" if safe else "stuck", ("publishing",))
        hint = ("Можно попробовать ещё раз." if safe else
                f"Проверьте канал. Если поста там нет: /reopen {sub_id}")
        await update_card(bot, sub_id, "⚠️ Ошибка публикации", k.moderation(sub_id) if safe else None)
        await verdict(bot, sub, f"⚠️ <b>Заявка #{sub_id} не опубликована</b>\n"
                                f"<code>{escape(message[:500])}</code>\n{hint}")
        await logs.audit(bot, actor, "Ошибка публикации", sub_id, message)
        return "Ошибка публикации, подробности в топике."

    await db.set_status(sub_id, "approved", ("publishing",))
    await finish(bot, actor, sub_id, "✅ Опубликована", "Публикация",
                 f"🎉 Ваш пост #{sub_id} опубликован в «{label}».")
    return "✅ Опубликовано"


# Второй вариант шаблона принимает кнопки карточек старой версии бота
@router.callback_query(F.data.regexp(r"^(?:mod:(\w+)|mod_(approve|reject|reject_reason)):(\d+)$").as_("match"))
async def moderate(cb: CallbackQuery, bot: Bot, match: re.Match):
    if not await db.is_admin(cb.from_user.id):
        return await cb.answer("⛔ Нет прав администратора.", show_alert=True)
    action = match[1] or {"reject_reason": "custom"}.get(match[2], match[2])
    sub_id = int(match[3])
    sub = await db.get_submission(sub_id)
    if not sub or sub["status"] not in OPEN:
        return await cb.answer("Заявка уже обработана или не найдена.", show_alert=True)
    held = sub["status"] == "hold"

    if action == "approve":
        await cb.answer("Публикую…")
        result = await publish(bot, cb.from_user, sub_id)
        logger.info("Заявка #%s: %s", sub_id, result)
    elif action in ("reject", "back"):
        await cb.answer()
        markup = k.reasons(sub_id) if action == "reject" else k.moderation(sub_id, held)
        await bot.edit_message_reply_markup(
            chat_id=cb.message.chat.id, message_id=cb.message.message_id, reply_markup=markup)
    elif action.startswith("r_"):
        await cb.answer()
        await reject(bot, cb.from_user, sub_id, k.REJECT_REASONS.get(action[2:], ""))
    elif action == "hold":
        await cb.answer("Отложено")
        if await db.set_status(sub_id, "hold", ("pending",)):
            await update_card(bot, sub_id, "⏸ Отложена", k.moderation(sub_id, held=True))
            await verdict(bot, sub, f"⏸ Заявка <b>#{sub_id}</b> отложена: {escape(cb.from_user.full_name)}")
            await logs.audit(bot, cb.from_user, "Отложено", sub_id)
    elif action in ("custom", "revision"):
        await cb.answer()
        ask = "причину отказа" if action == "custom" else "что нужно исправить"
        prompt = await bot.send_message(
            sub["mod_chat_id"],
            f"✍️ {escape(cb.from_user.full_name)}, ответьте <b>реплаем на это сообщение</b>: {ask} (#{sub_id}).",
            message_thread_id=sub["mod_topic_id"] or None,
            reply_markup=k.kb([k.b("Отмена", "modcancel")]))
        await db.execute("INSERT OR REPLACE INTO prompts VALUES (?,?,?,?,?)",
                         (sub["mod_chat_id"], prompt.message_id, cb.from_user.id, sub_id, action))


@router.callback_query(F.data == "modcancel")
async def cancel_prompt(cb: CallbackQuery):
    count, _ = await db.execute(
        "DELETE FROM prompts WHERE chat_id=? AND message_id=? AND admin_id=?",
        (cb.message.chat.id, cb.message.message_id, cb.from_user.id))
    if not count:
        return await cb.answer("Отменить может только тот, кто начал.", show_alert=True)
    await cb.message.delete()
    await cb.answer("Отменено")


async def prompt_filter(message: Message):
    """Срабатывает только на реплай нужного админа на запрос бота."""
    if not message.reply_to_message or not message.from_user or not message.text:
        return False
    row = await db.fetch_one(
        "SELECT * FROM prompts WHERE chat_id=? AND message_id=? AND admin_id=?",
        (message.chat.id, message.reply_to_message.message_id, message.from_user.id))
    return {"prompt": row} if row else False


@router.message(prompt_filter)
async def prompt_reply(message: Message, bot: Bot, prompt: dict):
    if not await db.is_admin(message.from_user.id):
        return
    text = message.text.strip()
    if text.startswith("/") or len(text) > 800:
        return await message.reply("Нужен обычный текст до 800 символов, ответом на запрос.")
    await db.execute("DELETE FROM prompts WHERE chat_id=? AND message_id=?",
                     (prompt["chat_id"], prompt["message_id"]))
    handler = reject if prompt["kind"] == "custom" else revision
    if not await handler(bot, message.from_user, prompt["sub_id"], text):
        await message.reply("⚠️ Заявка уже обработана.")
