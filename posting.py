"""Сборка и отправка поста: подпись, форматирование, медиагруппы, кнопки."""
import json
import logging
from typing import Any, Dict, List, Optional

from aiogram import Bot
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    LinkPreviewOptions,
    MessageEntity,
)

import config

logger = logging.getLogger("cottaven.posting")

PREFIX = "COTTAVEN RP • "
LINK_WORD = "Подписаться"


class DeliveryError(Exception):
    """sent — что уже успело уйти; original — исходная ошибка Telegram."""

    def __init__(self, sent: List[int], original: Exception):
        super().__init__(str(original))
        self.sent = sent
        self.original = original


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def dump_entities(entities: Optional[List[MessageEntity]]) -> str:
    return json.dumps(
        [e.model_dump(mode="json", exclude_none=True) for e in entities or []], ensure_ascii=False
    )


def with_footer(text: str, entities_json: Optional[str]) -> tuple[str, List[MessageEntity]]:
    entities = [MessageEntity(**e) for e in json.loads(entities_json or "[]")]
    head = f"{text}\n\n{PREFIX}" if text.strip() else PREFIX
    if config.CHANNEL_LINK:
        entities.append(
            MessageEntity(
                type="text_link",
                offset=utf16_len(head),
                length=utf16_len(LINK_WORD),
                url=config.CHANNEL_LINK,
            )
        )
    return head + LINK_WORD, entities


def too_long(text: str) -> bool:
    return utf16_len(with_footer(text, "[]")[0]) > 4096


def keyboard(buttons: List[Dict[str, str]]) -> Optional[InlineKeyboardMarkup]:
    rows = []
    for b in buttons:
        extra = {"style": b["style"]} if b.get("style") in ("primary", "success", "danger") else {}
        rows.append([InlineKeyboardButton(text=b["text"], url=b["url"], **extra)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def content_of(sub: Dict[str, Any]) -> Dict[str, Any]:
    """Содержимое заявки, включая заявки из старой версии бота."""
    if sub.get("media_json"):
        media = json.loads(sub["media_json"])
    else:
        media = [{"type": "photo", "id": f} for f in json.loads(sub.get("photos_json") or "[]")]
    return {
        "text": sub.get("text_content") or "",
        "entities": sub.get("entities_json") or "[]",
        "media": media,
        "buttons": json.loads(sub.get("buttons_json") or "[]"),
    }


async def deliver(
    bot: Bot, chat_id: int, content: Dict[str, Any], thread_id: Optional[int] = None
) -> List[int]:
    """Отправляет пост и возвращает id всех отправленных сообщений."""
    text, entities = with_footer(content["text"], content["entities"])
    media = content["media"][: config.MAX_MEDIA]
    kb = keyboard(content["buttons"])
    sent: List[int] = []
    common: Dict[str, Any] = {"chat_id": chat_id, "message_thread_id": thread_id}
    fits = utf16_len(text) <= 1024

    async def send_text(body: str, ents, markup):
        msg = await bot.send_message(
            **common,
            text=body,
            entities=ents,
            parse_mode=None,
            reply_markup=markup,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        sent.append(msg.message_id)

    try:
        if not media:
            await send_text(text, entities, kb)
        elif len(media) == 1:
            item = media[0]
            method = getattr(bot, f"send_{item['type']}")  # send_photo / send_video / send_animation
            extra = {}
            if fits:
                extra = dict(caption=text, caption_entities=entities, parse_mode=None, reply_markup=kb)
            msg = await method(**common, **{item["type"]: item["id"]}, **extra)
            sent.append(msg.message_id)
            if not fits:
                await send_text(text, entities, kb)
        else:
            group = []
            for i, item in enumerate(media):
                cls = InputMediaVideo if item["type"] == "video" else InputMediaPhoto
                extra = {}
                if i == 0 and fits:
                    extra = dict(caption=text, caption_entities=entities, parse_mode=None)
                group.append(cls(media=item["id"], **extra))
            messages = await bot.send_media_group(**common, media=group)
            sent.extend(m.message_id for m in messages)
            if not fits:
                await send_text(text, entities, kb)
            elif kb:
                # Telegram не позволяет прикрепить кнопки к альбому
                await send_text("🔗 Ссылки к посту:", None, kb)
    except Exception as error:
        raise DeliveryError(sent, error) from error
    return sent


async def rollback(bot: Bot, chat_id: int, message_ids: List[int]) -> bool:
    """Удаляет частично отправленный пост."""
    ok = True
    for message_id in message_ids:
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception:
            logger.exception("Не удалось удалить сообщение %s в чате %s", message_id, chat_id)
            ok = False
    return ok
