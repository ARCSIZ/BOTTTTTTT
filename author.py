"""Всё, что делает автор поста (только в личке)."""
import asyncio
import json
import logging
import re
from html import escape
from urllib.parse import urlparse

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import config
import db
import keyboards as k
import logs
import moderation
import posting

logger = logging.getLogger("cottaven.author")
router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

_summaries: dict[int, asyncio.Task] = {}

STATUS = {
    "sending": "📤 отправляется", "pending": "⏳ на проверке", "hold": "⏸ отложена",
    "publishing": "📤 публикуется", "approved": "✅ опубликована", "rejected": "❌ отклонена",
    "revision": "✏️ на доработке", "resubmitted": "🔁 заменена новой версией",
    "failed": "⚠️ не отправлена", "stuck": "⚠️ проверяется администратором",
}


class Post(StatesGroup):
    channel = State()
    content = State()
    buttons = State()
    btn_text = State()
    btn_url = State()
    btn_style = State()
    confirm = State()


async def banned(user_id: int) -> bool:
    return await db.fetch_one("SELECT 1 FROM bans WHERE user_id=?", (user_id,)) is not None


async def limit_reached(user_id: int) -> bool:
    row = await db.fetch_one(
        "SELECT COUNT(*) AS n FROM submissions WHERE author_id=? "
        "AND status IN ('sending','pending','hold','publishing')", (user_id,))
    return config.MAX_PENDING > 0 and row["n"] >= config.MAX_PENDING


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 <b>Предложка COTTAVEN RP</b>\n\n"
        f"Можно прикрепить до {config.MAX_MEDIA} фото и видео, оформить текст и добавить кнопки-ссылки.",
        reply_markup=k.main_menu())


@router.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Отменено.", reply_markup=k.main_menu())


@router.callback_query(F.data == "cancel_creation")
async def cancel_cb(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.message.edit_text("❌ Отменено.", reply_markup=k.main_menu())
    await cb.answer()


@router.callback_query(F.data == "create_post")
async def create(cb: CallbackQuery, state: FSMContext):
    if await banned(cb.from_user.id):
        return await cb.answer("Вам закрыт доступ к предложке.", show_alert=True)
    if await limit_reached(cb.from_user.id):
        return await cb.answer(
            f"У вас уже {config.MAX_PENDING} заявки на проверке. Дождитесь решения.", show_alert=True)
    await state.clear()
    await state.set_state(Post.channel)
    await cb.message.answer("📌 <b>Шаг 1 из 3.</b> Выберите канал:", reply_markup=k.channels())
    await cb.answer()


async def show_content_step(message: Message, data: dict):
    media = data.get("media", [])
    text = data.get("text", "")
    await message.answer(
        "📝 <b>Шаг 2 из 3. Контент</b>\n"
        "Присылайте текст, фото и видео: альбомом или по одному. Новый текст заменяет старый. "
        "GIF прикрепляется только один.\n\n"
        f"🖼 Медиа: <b>{len(media)}/{config.MAX_MEDIA}</b>\n"
        f"🔤 Текст: <b>{'есть' if text else 'нет'}</b>",
        reply_markup=k.content(bool(media or text)))


@router.callback_query(Post.channel, F.data.startswith("target:"))
async def choose_channel(cb: CallbackQuery, state: FSMContext):
    target = cb.data.split(":")[1]
    if target not in config.CHANNELS:
        return await cb.answer()
    data = {"target": target, "media": [], "text": "", "entities": "[]", "buttons": []}
    await state.set_data(data)
    await state.set_state(Post.content)
    await show_content_step(cb.message, data)
    await cb.answer()


async def delayed_summary(message: Message, state: FSMContext):
    """Один ответ на весь альбом вместо десяти."""
    await asyncio.sleep(1.2)
    if await state.get_state() == Post.content.state:
        await show_content_step(message, await state.get_data())


@router.message(Post.content)
async def receive_content(message: Message, state: FSMContext):
    if message.text and message.text.startswith("/"):
        return await message.answer("Сейчас идёт создание поста. Отменить: /cancel")

    item = None
    if message.animation:  # проверяем раньше document: у GIF заполнены оба поля
        item = {"type": "animation", "id": message.animation.file_id}
    elif message.photo:
        item = {"type": "photo", "id": message.photo[-1].file_id}
    elif message.video:
        item = {"type": "video", "id": message.video.file_id}
    elif not message.text:
        return await message.answer("⚠️ Поддерживаются только текст, фото, видео и GIF.")

    data = await state.get_data()
    text = message.text or message.caption
    if text:
        if posting.too_long(text):
            await message.answer("⚠️ Текст вместе с подписью длиннее 4096 символов. Сократите и пришлите снова.")
        else:
            data["text"] = text
            data["entities"] = posting.dump_entities(message.entities or message.caption_entities)

    if item:
        media = data.get("media", [])
        mixed_gif = media and "animation" in (item["type"], media[0]["type"])
        if mixed_gif:
            await message.answer("⚠️ GIF нельзя объединить с другими файлами. Нажмите «Очистить», чтобы начать заново.")
        elif len(media) >= config.MAX_MEDIA:
            await message.answer(f"⚠️ Максимум {config.MAX_MEDIA} файлов, лишний пропущен.")
        else:
            media.append({**item, "order": message.message_id})
            media.sort(key=lambda m: m.get("order", 0))
            data["media"] = media

    await state.set_data(data)
    old = _summaries.pop(message.from_user.id, None)
    if old:
        old.cancel()
    _summaries[message.from_user.id] = asyncio.create_task(delayed_summary(message, state))


@router.callback_query(Post.content, F.data == "content_clear")
async def clear_content(cb: CallbackQuery, state: FSMContext):
    await state.update_data(media=[], text="", entities="[]")
    await show_content_step(cb.message, await state.get_data())
    await cb.answer("Очищено")


@router.callback_query(Post.content, F.data == "content_done")
async def content_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("media") and not data.get("text"):
        return await cb.answer("Пост пока пустой.", show_alert=True)
    await state.set_state(Post.buttons)
    await cb.message.answer(
        "🎛 <b>Шаг 3 из 3.</b> Добавьте кнопки или перейдите к предпросмотру.",
        reply_markup=k.builder(data.get("buttons", [])))
    await cb.answer()


@router.callback_query(Post.buttons, F.data == "edit_content")
@router.callback_query(Post.confirm, F.data == "edit_content")
async def edit_content(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Post.content)
    await show_content_step(cb.message, await state.get_data())
    await cb.answer()


@router.callback_query(Post.confirm, F.data == "back_to_buttons")
async def back_to_buttons(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Post.buttons)
    data = await state.get_data()
    await cb.message.answer("🎛 Кнопки поста:", reply_markup=k.builder(data.get("buttons", [])))
    await cb.answer()


@router.callback_query(Post.buttons, F.data == "add_btn")
async def add_button(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if len(data.get("buttons", [])) >= config.MAX_BUTTONS:
        return await cb.answer("Больше кнопок добавить нельзя.", show_alert=True)
    await state.set_state(Post.btn_text)
    await cb.message.answer("✏️ Введите текст кнопки (до 40 символов):")
    await cb.answer()


@router.message(Post.btn_text)
async def button_text(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if not text or len(text) > 40 or text.startswith("/"):
        return await message.answer("⚠️ Нужен обычный текст до 40 символов. Отмена: /cancel")
    await state.update_data(btn_text=text)
    await state.set_state(Post.btn_url)
    await message.answer(f"🔗 Отправьте ссылку для кнопки «{escape(text)}»:")


def normalize_url(raw: str) -> str | None:
    url = raw.strip()
    if url.startswith("t.me/"):
        url = "https://" + url
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme in ("http", "https") and "." in host.strip(".") and not re.search(r"\s", url):
        return url
    return None


@router.message(Post.btn_url)
async def button_url(message: Message, state: FSMContext):
    url = normalize_url(message.text or "")
    if not url:
        return await message.answer("⚠️ Некорректная ссылка. Пример: https://t.me/channel")
    await state.update_data(btn_url=url)
    await state.set_state(Post.btn_style)
    await message.answer("🎨 Выберите цвет:", reply_markup=k.styles())


@router.callback_query(Post.btn_style, F.data.startswith("btn_style:"))
async def button_style(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    buttons = data.get("buttons", [])
    buttons.append({"text": data["btn_text"], "url": data["btn_url"], "style": cb.data.split(":")[1]})
    await state.update_data(buttons=buttons)
    await state.set_state(Post.buttons)
    await cb.message.edit_text("✅ Кнопка добавлена.", reply_markup=k.builder(buttons))
    await cb.answer()


@router.callback_query(Post.buttons, F.data.startswith("del_btn:"))
async def delete_button(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    buttons = data.get("buttons", [])
    index = int(cb.data.split(":")[1])
    if 0 <= index < len(buttons):
        buttons.pop(index)
        await state.update_data(buttons=buttons)
        await cb.message.edit_reply_markup(reply_markup=k.builder(buttons))
    await cb.answer()


@router.callback_query(Post.buttons, F.data == "to_preview")
async def preview(cb: CallbackQuery, state: FSMContext, bot: Bot):
    await cb.answer()
    data = await state.get_data()
    await cb.message.answer(f"👁 <b>Предпросмотр</b> ({config.CHANNELS[data['target']][0]}):")
    try:
        await posting.deliver(bot, cb.message.chat.id, data)
    except posting.DeliveryError as error:
        logger.warning("Ошибка предпросмотра: %s", error)
        return await cb.message.answer(
            "⚠️ Telegram не принял пост. Проверьте ссылки в кнопках и файлы.\n"
            f"<code>{escape(str(error.original))[:500]}</code>",
            reply_markup=k.builder(data.get("buttons", [])))
    await state.set_state(Post.confirm)
    await cb.message.answer("Всё верно?", reply_markup=k.confirm())


@router.callback_query(Post.confirm, F.data == "submit_post")
async def submit(cb: CallbackQuery, state: FSMContext, bot: Bot):
    user = cb.from_user
    if await banned(user.id):
        return await cb.answer("Вам закрыт доступ к предложке.", show_alert=True)
    if await limit_reached(user.id):
        return await cb.answer("Слишком много заявок на проверке.", show_alert=True)
    chat_id, topic_id = await db.destination("mod", config.MOD_CHAT_ID, config.MOD_TOPIC_ID)
    if not chat_id:
        return await cb.answer("Чат модерации ещё не настроен.", show_alert=True)
    await cb.answer("Отправляю…")

    data = await state.get_data()
    _, sub_id = await db.execute(
        "INSERT INTO submissions (author_id, author_username, author_name, target_channel, "
        "text_content, entities_json, media_json, buttons_json, status, mod_chat_id, mod_topic_id, parent_id) "
        "VALUES (?,?,?,?,?,?,?,?,'sending',?,?,?)",
        (user.id, user.username or "", user.full_name, data["target"], data.get("text", ""),
         data.get("entities", "[]"), json.dumps(data.get("media", [])),
         json.dumps(data.get("buttons", []), ensure_ascii=False), chat_id, topic_id or 0,
         data.get("parent_id")))

    try:
        await moderation.send_to_moderators(bot, await db.get_submission(sub_id))
    except Exception:
        logger.exception("Заявка #%s не доставлена модераторам", sub_id)
        await db.set_status(sub_id, "failed", ("sending",))
        return await cb.message.answer(
            "⚠️ Не удалось отправить заявку. Черновик сохранён, попробуйте ещё раз.",
            reply_markup=k.confirm())

    if data.get("parent_id"):
        await db.set_status(data["parent_id"], "resubmitted", ("revision",))
    await state.clear()
    await cb.message.edit_text(f"🎉 Заявка #{sub_id} отправлена на проверку.", reply_markup=k.main_menu())
    await logs.audit(bot, user, "Новая заявка", sub_id)


@router.callback_query(F.data == "my_subs")
async def my_submissions(cb: CallbackQuery):
    rows = await db.fetch_all(
        "SELECT id, status, reject_reason FROM submissions WHERE author_id=? ORDER BY id DESC LIMIT 10",
        (cb.from_user.id,))
    lines = ["📂 <b>Ваши последние заявки</b>"]
    for row in rows:
        line = f"#{row['id']}: {STATUS.get(row['status'], row['status'])}"
        if row["status"] in ("rejected", "revision") and row["reject_reason"]:
            line += f" ({escape(row['reject_reason'][:100])})"
        lines.append(line)
    await cb.message.answer("\n".join(lines) if rows else "Заявок пока нет.", reply_markup=k.main_menu())
    await cb.answer()


@router.callback_query(F.data.startswith("fix:"))
async def fix_submission(cb: CallbackQuery, state: FSMContext):
    sub = await db.get_submission(int(cb.data.split(":")[1]))
    if not sub or sub["author_id"] != cb.from_user.id or sub["status"] != "revision":
        return await cb.answer("Эта заявка уже недоступна для правки.", show_alert=True)
    if await banned(cb.from_user.id):
        return await cb.answer("Вам закрыт доступ к предложке.", show_alert=True)
    data = posting.content_of(sub)
    data.update(target=sub["target_channel"], parent_id=sub["id"])
    await state.set_data(data)
    await state.set_state(Post.content)
    await show_content_step(cb.message, data)
    await cb.answer()


@router.message()
async def fallback(message: Message):
    await message.answer("Чтобы предложить пост, нажмите кнопку ниже.", reply_markup=k.main_menu())


@router.callback_query(~F.data.startswith("mod"))
async def stale_button(cb: CallbackQuery):
    await cb.answer("Эта кнопка устарела. Отправьте /start", show_alert=True)
