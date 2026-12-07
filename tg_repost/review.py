"""Проверка постов в чате с ботом (личка админа или группа) и публикация в канал.

Под каждым постом кнопки: опубликовать, отклонить, изменить текст, заменить фото, убрать фото.
Состояние поста хранится прямо в кнопках: id первого фото в чате проверки, число фото и есть ли текст.
Поэтому кнопки продолжают работать и после перезапуска бота.
"""
import html

from telethon import Button, events

from .clients import bot
from .settings import REVIEW_CHAT, TARGET_CHANNEL, log

# Строка с источником в сообщении на проверку. При публикации всё, начиная с неё, отрезается.
SOURCE_MARKER = "\n\n➖➖➖\n📡 Источник:"

# Чего бот ждёт от человека после нажатия «Изменить текст» или «Заменить фото».
# Ключ — id пользователя, чтобы в группе не путать ответы разных людей.
# Значение: (действие "text" или "photo", id сообщения с кнопками, id первого фото, число фото, есть ли текст)
pending = {}


def review_buttons(first_photo_id, photo_count, has_text):
    payload = f"{first_photo_id}:{photo_count}:{int(has_text)}"
    photo_row = [Button.inline("🖼 Заменить фото" if photo_count else "🖼 Добавить фото", f"photo:{payload}")]
    if photo_count:
        photo_row.append(Button.inline("🗑 Убрать фото", f"nophoto:{payload}"))
    return [
        [Button.inline("✅ Опубликовать", f"ok:{payload}"), Button.inline("❌ Отклонить", f"no:{payload}")],
        [Button.inline("✏️ Изменить текст", f"edit:{payload}")],
        photo_row,
    ]


def photo_ids(first_photo_id, photo_count):
    return list(range(first_photo_id, first_photo_id + photo_count))


async def send_for_review(post_text, photo_paths, source_name, source_url):
    # Фото бот отправляет в чат проверки. При публикации бот переиспользует эти фото.
    first_photo_id, photo_count = 0, 0
    if photo_paths:
        sent = await bot.send_file(REVIEW_CHAT, photo_paths if len(photo_paths) > 1 else photo_paths[0])
        sent = sent if isinstance(sent, list) else [sent]
        first_photo_id, photo_count = sent[0].id, len(sent)

    source = html.escape(source_name)
    if source_url:
        source = f'<a href="{html.escape(source_url)}">{source}</a>'
    review_text = f"{post_text or '(без текста)'}{SOURCE_MARKER} {source}"

    buttons = review_buttons(first_photo_id, photo_count, bool(post_text))
    await bot.send_message(REVIEW_CHAT, review_text, buttons=buttons, link_preview=False)
    log.info("На проверку: %s, фото: %d", source_name, photo_count)


async def publish(first_photo_id, photo_count, text):
    if photo_count == 0:
        await bot.send_message(TARGET_CHANNEL, text)
        return
    photo_messages = await bot.get_messages(REVIEW_CHAT, ids=photo_ids(first_photo_id, photo_count))
    photos = [m.media for m in photo_messages if m and m.photo]
    if not photos:
        raise RuntimeError("фото поста удалены из чата проверки")
    await bot.send_file(TARGET_CHANNEL, photos if len(photos) > 1 else photos[0], caption=text)


async def publish_or_report(first_photo_id, photo_count, text):
    """Публикует пост. Возвращает False и пишет в чат проверки, если Telegram отказал."""
    try:
        await publish(first_photo_id, photo_count, text)
        return True
    except Exception as error:
        log.exception("Не удалось опубликовать пост")
        too_long = "caption" in str(error).lower()
        hint = " Подпись к фото ограничена 1024 символами: сократите текст или уберите фото." if too_long else ""
        await bot.send_message(REVIEW_CHAT, f"⚠️ Не удалось опубликовать: {html.escape(str(error))}.{hint}")
        return False


async def delete_photos(first_photo_id, photo_count):
    if not photo_count:
        return
    try:
        await bot.delete_messages(REVIEW_CHAT, photo_ids(first_photo_id, photo_count))
    except Exception:
        log.warning("Не удалось удалить старые фото из чата проверки")


async def ask(event, text, placeholder):
    """Просьба прислать текст или фото. Ответом на это сообщение бот увидит ответ и в группе."""
    await bot.send_message(
        REVIEW_CHAT, text, reply_to=event.message_id,
        buttons=Button.force_reply(selective=False, placeholder=placeholder),
    )


async def on_review_button(event):
    if event.data == b"done":
        await event.answer()
        return

    action, first_photo_id, photo_count, has_text = event.data.decode().split(":")
    first_photo_id, photo_count, has_text = int(first_photo_id), int(photo_count), has_text == "1"
    pending.pop(event.sender_id, None)  # любое нажатие отменяет прежнее ожидание текста или фото

    if action == "no":
        await event.edit(buttons=Button.inline("❌ Отклонено", b"done"))
        await event.answer()

    elif action == "edit":
        pending[event.sender_id] = ("text", event.message_id, first_photo_id, photo_count, has_text)
        await event.answer()
        await ask(event, "Пришлите новый текст поста ответом на это сообщение — он сразу опубликуется.",
                  "Новый текст поста")

    elif action == "photo":
        pending[event.sender_id] = ("photo", event.message_id, first_photo_id, photo_count, has_text)
        await event.answer()
        await ask(event, "Пришлите новое фото или альбом ответом на это сообщение.", "Новое фото")

    elif action == "nophoto":
        if not has_text:
            await event.answer("В посте нет текста: без фото публиковать нечего.", alert=True)
            return
        await delete_photos(first_photo_id, photo_count)
        await event.edit(buttons=review_buttons(0, 0, has_text))
        await event.answer("Фото убрано")

    else:  # ok
        await event.answer("Публикую…")
        control_message = await event.get_message()
        text = control_message.text.rpartition(SOURCE_MARKER)[0].strip() if has_text else ""
        if await publish_or_report(first_photo_id, photo_count, text):
            await event.edit(buttons=Button.inline("✅ Опубликовано", b"done"))


async def replace_photos(sender_id, messages):
    _, control_id, old_first_id, old_count, has_text = pending.pop(sender_id)
    ids = sorted(m.id for m in messages)
    if ids != photo_ids(ids[0], len(ids)):
        # Публикация берёт фото подряд идущими id. Если между ними оказались чужие сообщения — пересылаем фото заново.
        sent = await bot.send_file(REVIEW_CHAT, [m.media for m in messages])
        ids = [m.id for m in (sent if isinstance(sent, list) else [sent])]
    await delete_photos(old_first_id, old_count)
    await bot.edit_message(REVIEW_CHAT, control_id, buttons=review_buttons(ids[0], len(ids), has_text))
    await bot.send_message(REVIEW_CHAT, "🖼 Фото заменено. Нажмите «✅ Опубликовать» под постом.", reply_to=control_id)


async def on_review_chat_message(event):
    task = pending.get(event.sender_id)
    if task is None:
        return
    action, control_id, first_photo_id, photo_count, _ = task

    if action == "text":
        if not event.text:
            return
        pending.pop(event.sender_id)
        if await publish_or_report(first_photo_id, photo_count, event.text):
            await bot.edit_message(REVIEW_CHAT, control_id, buttons=Button.inline("✅ Опубликовано с правками", b"done"))
            await event.reply("Опубликовано.")

    elif action == "photo":
        if event.message.grouped_id:
            return  # альбом придёт целиком в on_review_chat_album
        if not event.photo:
            await event.reply("Это не фото. Пришлите фото (не файлом) или нажмите другую кнопку под постом.")
            return
        await replace_photos(event.sender_id, [event.message])


async def on_review_chat_album(event):
    sender_id = event.messages[0].sender_id
    task = pending.get(sender_id)
    if task is None or task[0] != "photo":
        return
    photos = [m for m in event.messages if m.photo]
    if not photos:
        await event.messages[0].reply("В альбоме нет фото. Видео и файлы не поддерживаются.")
        return
    await replace_photos(sender_id, photos)


def register():
    bot.add_event_handler(on_review_button, events.CallbackQuery(chats=REVIEW_CHAT))
    bot.add_event_handler(on_review_chat_message, events.NewMessage(chats=REVIEW_CHAT, incoming=True))
    bot.add_event_handler(on_review_chat_album, events.Album(chats=REVIEW_CHAT))
