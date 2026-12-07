"""Прослушивание Telegram-каналов из config.yaml (sources)."""
import tempfile

from telethon import events
from telethon.tl.types import Channel

from .ai import rewrite
from .clients import user
from .review import send_for_review
from .settings import config, log
from .text_cleaning import clean_text, is_marked_as_ad


async def on_telegram_post(chat, messages, text):
    source_name = getattr(chat, "title", None) or str(chat.id)
    if text and is_marked_as_ad(text):
        log.info("Пропущена реклама: %s", source_name)
        return

    post_text = ""
    cleaned = clean_text(text or "")
    if cleaned:
        post_text = await rewrite(config["deepseek"]["prompt"], cleaned)
        if post_text is None:
            log.info("Пропущен модерацией модели (реклама): %s", source_name)
            return

    photo_messages = [m for m in messages if m.photo]
    if not post_text and not photo_messages:
        return  # стикеры, опросы, видео без текста и т.п.

    source_url = None
    if isinstance(chat, Channel):  # каналы и супергруппы; у старых обычных групп ссылок на сообщения нет
        if chat.username:
            source_url = f"https://t.me/{chat.username}/{messages[0].id}"
        else:
            source_url = f"https://t.me/c/{chat.id}/{messages[0].id}"

    with tempfile.TemporaryDirectory() as tmp_dir:
        photo_paths = [await m.download_media(file=tmp_dir) for m in photo_messages]
        await send_for_review(post_text, photo_paths, source_name, source_url)


async def on_source_message(event):
    if event.message.grouped_id:
        return  # часть альбома, придёт целиком в on_source_album
    await on_telegram_post(await event.get_chat(), [event.message], event.message.text)


async def on_source_album(event):
    await on_telegram_post(await event.get_chat(), event.messages, event.text)


def register():
    user.add_event_handler(on_source_message, events.NewMessage(chats=config["sources"]))
    user.add_event_handler(on_source_album, events.Album(chats=config["sources"]))
