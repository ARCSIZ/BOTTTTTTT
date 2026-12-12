from typing import List

from aiogram.types import InlineKeyboardButton as Btn
from aiogram.types import InlineKeyboardMarkup

import config

REJECT_REASONS = {
    "topic": "Не по теме канала",
    "proof": "Нет доказательств или скриншотов",
    "format": "Оформление не подходит",
    "dup": "Такой пост уже был",
}
STYLE_ICONS = {"primary": "🔵", "success": "🟢", "danger": "🔴", "default": "⚪"}


def kb(*rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


def b(text: str, data: str, style: str | None = None) -> Btn:
    return Btn(text=text, callback_data=data, **({"style": style} if style else {}))


CANCEL = [b("❌ Отмена", "cancel_creation", "danger")]


def main_menu():
    link = [Btn(text="📢 Наш канал", url=config.CHANNEL_LINK)] if config.CHANNEL_LINK else []
    return kb([b("📝 Предложить пост", "create_post", "primary")], [b("📂 Мои заявки", "my_subs")], link)


def channels():
    return kb(
        [b("🏛 Основной ТГК", "target:main", "primary")],
        [b("📰 ТГК для РП новостей", "target:rp", "success")],
        CANCEL,
    )


def content(has_content: bool):
    return kb(
        [b("Готово ➡️", "content_done", "success")] if has_content else [],
        [b("🧹 Очистить", "content_clear")] if has_content else [],
        CANCEL,
    )


def builder(buttons: List[dict]):
    rows = [
        [b(f"{STYLE_ICONS.get(x.get('style'), '⚪')} {x['text']} (удалить)", f"del_btn:{i}")]
        for i, x in enumerate(buttons)
    ]
    if len(buttons) < config.MAX_BUTTONS:
        rows.append([b("➕ Добавить кнопку", "add_btn", "primary")])
    rows += [[b("👁 Предпросмотр", "to_preview", "success")], [b("⬅️ Контент", "edit_content")], CANCEL]
    return kb(*rows)


def styles():
    return kb(
        [b("🔵 Синяя", "btn_style:primary", "primary"), b("🟢 Зелёная", "btn_style:success", "success")],
        [b("🔴 Красная", "btn_style:danger", "danger"), b("⚪ Обычная", "btn_style:default")],
    )


def confirm():
    return kb(
        [b("🚀 Отправить на проверку", "submit_post", "success")],
        [b("✏️ Текст и медиа", "edit_content"), b("🎛 Кнопки", "back_to_buttons")],
        CANCEL,
    )


def moderation(sub_id: int, held: bool = False):
    return kb(
        [b("✅ Опубликовать", f"mod:approve:{sub_id}", "success"),
         b("❌ Отклонить", f"mod:reject:{sub_id}", "danger")],
        [b("✏️ На доработку", f"mod:revision:{sub_id}")]
        + ([] if held else [b("⏸ Отложить", f"mod:hold:{sub_id}")]),
    )


def reasons(sub_id: int):
    rows = [[b(label, f"mod:r_{code}:{sub_id}")] for code, label in REJECT_REASONS.items()]
    rows += [
        [b("💬 Своя причина", f"mod:custom:{sub_id}"), b("Без причины", f"mod:r_none:{sub_id}")],
        [b("⬅️ Назад", f"mod:back:{sub_id}")],
    ]
    return kb(*rows)
