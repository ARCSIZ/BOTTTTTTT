"""Команды владельца и администраторов."""
import os
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import FSInputFile, Message

import config
import db
import keyboards as k
import logs
import moderation

router = Router()


def is_owner(message: Message) -> bool:
    return bool(message.from_user) and message.from_user.id == config.OWNER_ID


async def admin_only(message: Message) -> bool:
    return bool(message.from_user) and await db.is_admin(message.from_user.id)


def target_of(message: Message, command: CommandObject) -> tuple[int | None, str]:
    """(id, остальной текст). Явный ID важнее реплая."""
    args = (command.args or "").split(maxsplit=1)
    if args and args[0].isdigit():
        return int(args[0]), args[1] if len(args) > 1 else ""
    reply = message.reply_to_message
    # В топике форума обычное сообщение считается реплаем на создание топика
    if reply and not reply.forum_topic_created and reply.from_user and not reply.from_user.is_bot:
        return reply.from_user.id, command.args or ""
    return None, ""


@router.message(Command("setmod", "setlog"))
async def bind_chat(message: Message, command: CommandObject, bot: Bot):
    if not is_owner(message):
        return
    if message.chat.type == "private":
        return await message.answer("Вызовите команду в нужном чате или топике.")
    prefix = "mod" if command.command == "setmod" else "log"
    topic = message.message_thread_id if message.is_topic_message else 0
    await db.set_setting(f"{prefix}_chat_id", message.chat.id)
    await db.set_setting(f"{prefix}_topic_id", topic or 0)
    await message.answer("✅ Чат модерации привязан." if prefix == "mod" else "✅ Лог-топик привязан.")
    await logs.audit(bot, message.from_user, f"/{command.command}", details=f"{message.chat.id}/{topic}")


@router.message(Command("addadmin", "deladmin"))
async def manage_admins(message: Message, command: CommandObject, bot: Bot):
    if not is_owner(message):
        return
    user_id, _ = target_of(message, command)
    if not user_id or user_id == config.OWNER_ID:
        return await message.answer("Укажите ID или ответьте командой на сообщение пользователя.")
    if command.command == "deladmin":
        count, _ = await db.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
        if not count:
            return await message.answer("Такого администратора нет.")
    else:
        try:
            chat = await bot.get_chat(user_id)
            name, username = chat.full_name, chat.username or ""
        except Exception:
            name, username = f"ID {user_id}", ""
        await db.execute(
            "INSERT OR REPLACE INTO admins (user_id, username, full_name, added_by) VALUES (?,?,?,?)",
            (user_id, username, name, message.from_user.id))
    await message.answer(f"✅ Готово: <code>{user_id}</code>")
    await logs.audit(bot, message.from_user, f"/{command.command}", details=str(user_id))


@router.message(Command("admins"), admin_only)
async def list_admins(message: Message):
    rows = await db.fetch_all("SELECT * FROM admins ORDER BY added_at")
    lines = [f"👑 Владелец: <code>{config.OWNER_ID}</code>"]
    lines += [f"🛡 {escape(r['full_name'] or '—')}: <code>{r['user_id']}</code>" for r in rows]
    await message.answer("\n".join(lines))


@router.message(Command("ban", "unban"), admin_only)
async def ban(message: Message, command: CommandObject, bot: Bot):
    user_id, reason = target_of(message, command)
    if not user_id:
        return await message.answer("Формат: <code>/ban ID причина</code>")
    if await db.is_admin(user_id):
        return await message.answer("Администратора заблокировать нельзя.")
    if command.command == "ban":
        await db.execute("INSERT OR REPLACE INTO bans VALUES (?,?)", (user_id, reason))
    else:
        await db.execute("DELETE FROM bans WHERE user_id=?", (user_id,))
    await message.answer(f"✅ /{command.command} <code>{user_id}</code>")
    await logs.audit(bot, message.from_user, f"/{command.command}", details=f"{user_id} {reason}")


@router.message(Command("queue"), admin_only)
async def queue(message: Message):
    rows = await db.fetch_all(
        "SELECT * FROM submissions WHERE status IN ('pending','hold','stuck') ORDER BY id LIMIT 30")
    lines = ["📋 <b>Очередь</b>"]
    for r in rows:
        line = f"#{r['id']} [{r['status']}] {escape((r['author_name'] or '—')[:30])}"
        chat = str(r["mod_chat_id"])
        if chat.startswith("-100") and r["mod_control_msg_id"]:
            line += f" <a href='https://t.me/c/{chat[4:]}/{r['mod_control_msg_id']}'>открыть</a>"
        lines.append(line)
    await message.answer("\n".join(lines) if rows else "Очередь пуста.")


@router.message(Command("reopen"), admin_only)
async def reopen(message: Message, command: CommandObject, bot: Bot):
    if not (command.args or "").isdigit():
        return await message.answer("Формат: <code>/reopen номер</code>")
    sub_id = int(command.args)
    if not await db.set_status(sub_id, "pending", ("stuck",)):
        return await message.answer("Эта заявка не зависала.")
    await moderation.update_card(bot, sub_id, "⏳ Ожидает решения", k.moderation(sub_id))
    await message.answer(f"✅ Заявка #{sub_id} возвращена в очередь.")
    await logs.audit(bot, message.from_user, "/reopen", sub_id)


@router.message(Command("log"), admin_only)
async def show_log(message: Message):
    rows = await db.fetch_all("SELECT * FROM actions ORDER BY id DESC LIMIT 20")
    lines = ["🧾 <b>Последние действия (UTC)</b>"]
    lines += [
        f"{r['ts'][5:16]} {escape(r['action'])}" + (f" #{r['sub_id']}" if r["sub_id"] else "")
        + f": {escape((r['actor_name'] or '')[:30])}"
        for r in rows
    ]
    await message.answer("\n".join(lines))


@router.message(Command("logfile"), F.chat.type == "private")
async def log_file(message: Message):
    if is_owner(message) and os.path.exists(logs.LOG_FILE):
        await message.answer_document(FSInputFile(logs.LOG_FILE))
