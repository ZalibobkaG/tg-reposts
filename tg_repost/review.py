"""Проверка постов в чате с ботом (личка админа или группа) и публикация в канал.

Каждый пост приходит карточкой — максимально похоже на то, как он будет выглядеть в канале:
- одно фото и текст, который влезает в подпись, — одно сообщение: фото, подпись и кнопки;
- альбом или длинный текст — фото отдельно, текст с кнопками отдельно (к альбому кнопки не прикрепить).

Состояние поста хранится прямо в кнопках: «id первого фото:число фото:есть ли текст».
«0:1» значит, что фото — это само сообщение с кнопками. Поэтому кнопки работают и после перезапуска бота.
"""
import html
import re
import tempfile

from telethon import Button, events, types
from telethon.extensions import html as tg_html

from .clients import bot, user
from .settings import REVIEW_CHAT, TARGET_CHANNEL, log

# Строка с источником в карточке. При публикации всё, начиная с неё, отрезается.
SOURCE_MARKER = "\n\n➖➖➖\n📡 Источник:"
NO_TEXT = "(без текста)"
CAPTION_LIMIT = 1024  # лимит подписи к фото у бота; карточка на проверке отправляется ботом
TEXT_LIMIT = 4096  # лимит текстового сообщения

EXPANDABLE_QUOTE = re.compile(r"<blockquote expandable>(.*?)</blockquote>", re.DOTALL)

# Чего бот ждёт от человека после нажатия «Изменить текст» или «Заменить фото».
# Ключ — id пользователя, чтобы в группе не путать ответы разных людей.
# Значение: (действие "text" или "photo", id карточки, id первого фото, число фото, есть ли текст, id просьбы бота)
pending = {}


# ---------- Карточка поста ----------

def visible_length(html_text):
    """Длина текста так, как её считает Telegram: без HTML-тегов, в UTF-16."""
    plain, _ = tg_html.parse(html_text)
    return len(plain.encode("utf-16-le")) // 2


def has_expandable_quote(post_text):
    return bool(post_text and EXPANDABLE_QUOTE.search(post_text))


def card_text(post_text, source_html):
    return f"{post_text or NO_TEXT}{SOURCE_MARKER}{source_html}"


def split_card_text(text, has_text):
    """Текст карточки → (текст поста, HTML источника)."""
    post, marker, source = text.rpartition(SOURCE_MARKER)
    if not marker:  # карточка без строки источника
        post, source = text, ""
    return (post.strip() if has_text else ""), source


def photo_ids(control_id, first_photo_id, photo_count):
    if first_photo_id == 0 and photo_count == 1:
        return [control_id]  # фото — это сама карточка
    return list(range(first_photo_id, first_photo_id + photo_count))


def disabled_button(text):
    """Серая кнопка, которую нельзя нажать (Bot API 10.3)."""
    return [[types.KeyboardInlineButton(text, types.InlineButtonTypeDisabled())]]


def review_buttons(first_photo_id, photo_count, has_text, post_text):
    payload = f"{first_photo_id}:{photo_count}:{int(has_text)}"
    text_row = [Button.inline("✏️ Изменить текст", f"edit:{payload}")]
    if has_expandable_quote(post_text):
        text_row.append(Button.inline("📖 Развернуть цитату", f"unquote:{payload}"))
    photo_row = [Button.inline("🖼 Заменить фото" if photo_count else "🖼 Добавить фото", f"photo:{payload}")]
    if photo_count:
        photo_row.append(Button.inline("🗑 Убрать фото", f"nophoto:{payload}"))
    return [
        [
            Button.inline("✅ Опубликовать", f"ok:{payload}", style="success"),
            Button.inline("❌ Отклонить", f"no:{payload}", style="danger"),
        ],
        text_row,
        photo_row,
    ]


async def send_card(post_text, photos, source_html):
    """Присылает карточку поста. photos — пути к файлам или media уже отправленных сообщений."""
    text = card_text(post_text, source_html)
    has_text = bool(post_text)

    if len(photos) == 1 and visible_length(text) <= CAPTION_LIMIT:
        buttons = review_buttons(0, 1, has_text, post_text)
        await bot.send_file(REVIEW_CHAT, photos[0], caption=text, buttons=buttons)
        return

    first_photo_id, photo_count = 0, 0
    if photos:
        sent = await bot.send_file(REVIEW_CHAT, photos if len(photos) > 1 else photos[0])
        sent = sent if isinstance(sent, list) else [sent]
        first_photo_id, photo_count = sent[0].id, len(sent)
    buttons = review_buttons(first_photo_id, photo_count, has_text, post_text)
    await bot.send_message(REVIEW_CHAT, text, buttons=buttons, link_preview=False)


async def get_photos(control_id, first_photo_id, photo_count):
    if not photo_count:
        return []
    messages = await bot.get_messages(REVIEW_CHAT, ids=photo_ids(control_id, first_photo_id, photo_count))
    return [m.media for m in messages if m and m.photo]


async def delete_quietly(ids):
    ids = [i for i in ids if i]
    if not ids:
        return
    try:
        await bot.delete_messages(REVIEW_CHAT, ids)
    except Exception:
        log.warning("Не удалось удалить сообщения %s из чата проверки", ids)


async def resend_card(control_id, first_photo_id, photo_count, has_text, *, post_text=None, photos=None):
    """Пересобирает карточку с новым текстом и/или фото: присылает новую, удаляет старую."""
    control = (await bot.get_messages(REVIEW_CHAT, ids=[control_id]))[0]
    old_post, source_html = split_card_text(control.text, has_text)
    if post_text is None:
        post_text = old_post
    if photos is None:
        photos = await get_photos(control_id, first_photo_id, photo_count)
    await send_card(post_text, photos, source_html)
    await delete_quietly(set(photo_ids(control_id, first_photo_id, photo_count)) | {control_id})


async def send_for_review(post_text, photo_paths, source_name, source_url):
    source_html = " " + html.escape(source_name)
    if source_url:
        source_html = f' <a href="{html.escape(source_url)}">{html.escape(source_name)}</a>'
    await send_card(post_text, photo_paths, source_html)
    log.info("На проверку: %s, фото: %d", source_name, len(photo_paths))


# ---------- Публикация ----------

async def publish(photos, text):
    """Публикует пост через ваш аккаунт: с Premium подпись к фото может быть до 4096 символов, у бота — 1024."""
    if not photos:
        await user.send_message(TARGET_CHANNEL, text)
        return
    # Фото лежат в чате бота, у аккаунта к ним доступа нет: бот скачивает их, аккаунт загружает заново
    with tempfile.TemporaryDirectory() as tmp_dir:
        paths = [await bot.download_media(photo, file=tmp_dir) for photo in photos]
        await user.send_file(TARGET_CHANNEL, paths if len(paths) > 1 else paths[0], caption=text)


async def publish_or_report(photos, text):
    """Публикует пост. Возвращает False и пишет в чат проверки, если Telegram отказал."""
    try:
        await publish(photos, text)
        return True
    except Exception as error:
        log.exception("Не удалось опубликовать пост")
        too_long = "caption" in str(error).lower()
        hint = " Подпись к фото ограничена 4096 символами (с Premium): сократите текст или уберите фото." if too_long else ""
        await bot.send_message(REVIEW_CHAT, f"⚠️ Не удалось опубликовать: {html.escape(str(error))}.{hint}")
        return False


# ---------- Кнопки ----------

async def ask(event, text, placeholder):
    """Просьба прислать текст или фото. Ответом на это сообщение бот увидит ответ и в группе."""
    message = await bot.send_message(
        REVIEW_CHAT, text, reply_to=event.message_id,
        buttons=Button.force_reply(selective=False, placeholder=placeholder),
    )
    return message.id


async def on_review_button(event):
    if event.data == b"done":  # кнопки старых карточек
        await event.answer()
        return

    action, first_photo_id, photo_count, has_text = event.data.decode().split(":")
    first_photo_id, photo_count, has_text = int(first_photo_id), int(photo_count), has_text == "1"
    control_id = event.message_id

    previous = pending.pop(event.sender_id, None)  # любое нажатие отменяет прежнее ожидание текста или фото
    if previous:
        await delete_quietly([previous[5]])

    if action == "no":
        await event.edit(buttons=disabled_button("❌ Отклонено"))
        await event.answer()

    elif action == "edit":
        await event.answer()
        prompt_id = await ask(event, "Пришлите новый текст поста ответом на это сообщение. "
                                     "Он заменит текст в карточке, опубликовать можно будет после проверки.",
                              "Новый текст поста")
        pending[event.sender_id] = ("text", control_id, first_photo_id, photo_count, has_text, prompt_id)

    elif action == "photo":
        await event.answer()
        prompt_id = await ask(event, "Пришлите новое фото или альбом ответом на это сообщение.", "Новое фото")
        pending[event.sender_id] = ("photo", control_id, first_photo_id, photo_count, has_text, prompt_id)

    elif action == "nophoto":
        if not has_text:
            await event.answer("В посте нет текста: без фото публиковать нечего.", alert=True)
            return
        await event.answer("Убираю фото…")
        await resend_card(control_id, first_photo_id, photo_count, has_text, photos=[])

    elif action == "unquote":
        control = await event.get_message()
        post, source_html = split_card_text(control.text, has_text)
        post = EXPANDABLE_QUOTE.sub(r"\1", post)
        await event.edit(card_text(post, source_html), buttons=review_buttons(first_photo_id, photo_count, has_text, post),
                         link_preview=False)
        await event.answer("Цитата развёрнута")

    else:  # ok
        await event.answer("Публикую…")
        control = await event.get_message()
        post, _ = split_card_text(control.text, has_text)
        photos = await get_photos(control_id, first_photo_id, photo_count)
        if photo_count and not photos:
            await bot.send_message(REVIEW_CHAT, "⚠️ Не удалось опубликовать: фото поста удалены из чата проверки.")
            return
        if await publish_or_report(photos, post):
            await event.edit(buttons=disabled_button("✅ Опубликовано"))


# ---------- Ответы на просьбы бота ----------

async def on_review_chat_message(event):
    task = pending.get(event.sender_id)
    if task is None:
        return
    action, control_id, first_photo_id, photo_count, has_text, prompt_id = task

    if action == "text":
        if not event.text:
            return
        pending.pop(event.sender_id)
        await resend_card(control_id, first_photo_id, photo_count, True, post_text=event.text)
        await delete_quietly([prompt_id, event.message.id])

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


async def replace_photos(sender_id, messages):
    _, control_id, first_photo_id, photo_count, has_text, prompt_id = pending.pop(sender_id)
    await resend_card(control_id, first_photo_id, photo_count, has_text, photos=[m.media for m in messages])
    # Фото уже скопированы в новую карточку: убираем просьбу бота и присланные фото
    await delete_quietly([prompt_id] + [m.id for m in messages])


def register():
    bot.add_event_handler(on_review_button, events.CallbackQuery(chats=REVIEW_CHAT))
    bot.add_event_handler(on_review_chat_message, events.NewMessage(chats=REVIEW_CHAT, incoming=True))
    bot.add_event_handler(on_review_chat_album, events.Album(chats=REVIEW_CHAT))
