import asyncio
import html
import json
import logging
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

import feedparser
import yaml
from openai import AsyncOpenAI
from telethon import Button, TelegramClient, events
from telethon.tl.types import Channel

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("tg-repost")

config = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
secrets = yaml.safe_load(Path("secrets.yaml").read_text(encoding="utf-8"))

ADMIN_ID = config["admin_id"]
TARGET_CHANNEL = config["target_channel"]

# user — ваш аккаунт, читает источники; bot — присылает посты на проверку и публикует в канал
user = TelegramClient("data/user", secrets["api_id"], secrets["api_hash"])
bot = TelegramClient("data/bot", secrets["api_id"], secrets["api_hash"])
user.parse_mode = "html"
bot.parse_mode = "html"

deepseek = AsyncOpenAI(api_key=secrets["deepseek_api_key"], base_url=config["deepseek"]["base_url"])

# Пост, для которого нажали «Изменить»: (id сообщения с кнопками, id первого фото, число фото)
edit_target = None

# Строка с источником в сообщении на проверку. При публикации всё, начиная с неё, отрезается.
SOURCE_MARKER = "\n\n➖➖➖\n📡 Источник:"

# Явные пометки рекламы: такие посты пропускаем, не тратя запрос к DeepSeek
AD_MARKERS = re.compile(r"erid|#реклама|#промо|#partner|#ad\b|#sponsored|на правах рекламы", re.IGNORECASE)

# Ссылки на Telegram: посты, каналы, приглашения
TG_URL = r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"]*|tg://[^\s<>\"]*"
TG_LINK_TAG = re.compile(rf'<a\s[^>]*href="(?:{TG_URL})"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
TG_BARE_URL = re.compile(TG_URL, re.IGNORECASE)
MENTION = re.compile(r"(?<![\w@./])@\w{4,}")
HASHTAG = re.compile(r"(?<![\w&/])#\w+")
EMPTY_TAG = re.compile(r"<(b|i|u|s|code|em|strong)>\s*</\1>")

RSS_SEEN_PATH = Path("data/rss_seen.json")
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tg-repost RSS reader)"}


def clean_text(text):
    """Убирает хэштеги, @упоминания и ссылки на Telegram-посты и каналы."""
    text = TG_LINK_TAG.sub(r"\1", text)  # у ссылки на пост оставляем только текст, затем его почистит модель
    text = TG_BARE_URL.sub("", text)
    text = MENTION.sub("", text)
    text = HASHTAG.sub("", text)
    text = EMPTY_TAG.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def rewrite(prompt, text):
    """Возвращает текст поста или None, если модель решила пост пропустить (реклама, не по теме)."""
    response = await deepseek.chat.completions.create(
        model=config["deepseek"]["model"],
        messages=[{"role": "system", "content": prompt}, {"role": "user", "content": text}],
        extra_body={"thinking": {"type": "enabled" if config["deepseek"]["thinking"] else "disabled"}},
    )
    result = (response.choices[0].message.content or "").strip()
    if re.fullmatch(r"\W*SKIP\W*", result, re.IGNORECASE):
        return None
    return clean_text(result)


async def send_for_review(post_text, photo_paths, source_name, source_url):
    # Фото бот отправляет админу. При публикации бот переиспользует эти фото.
    first_photo_id, photo_count = 0, 0
    if photo_paths:
        sent = await bot.send_file(ADMIN_ID, photo_paths if len(photo_paths) > 1 else photo_paths[0])
        sent = sent if isinstance(sent, list) else [sent]
        first_photo_id, photo_count = sent[0].id, len(sent)

    payload = f"{first_photo_id}:{photo_count}:{int(bool(post_text))}"
    buttons = [[
        Button.inline("✅ Опубликовать", f"ok:{payload}"),
        Button.inline("✏️ Изменить", f"edit:{payload}"),
        Button.inline("❌", f"no:{payload}"),
    ]]

    source = html.escape(source_name)
    if source_url:
        source = f'<a href="{html.escape(source_url)}">{source}</a>'
    review_text = f"{post_text or '(без текста)'}{SOURCE_MARKER} {source}"

    await bot.send_message(ADMIN_ID, review_text, buttons=buttons, link_preview=False)
    log.info("На проверку: %s, фото: %d", source_name, photo_count)


async def on_telegram_post(chat, messages, text):
    source_name = getattr(chat, "title", None) or str(chat.id)
    if text and AD_MARKERS.search(text):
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


async def publish(first_photo_id, photo_count, text):
    if photo_count == 0:
        await bot.send_message(TARGET_CHANNEL, text)
        return
    photo_messages = await bot.get_messages(ADMIN_ID, ids=list(range(first_photo_id, first_photo_id + photo_count)))
    photos = [m.media for m in photo_messages]
    await bot.send_file(TARGET_CHANNEL, photos if len(photos) > 1 else photos[0], caption=text)


@user.on(events.NewMessage(chats=config["sources"]))
async def on_source_message(event):
    if event.message.grouped_id:
        return  # часть альбома, придёт целиком в on_source_album
    await on_telegram_post(await event.get_chat(), [event.message], event.message.text)


@user.on(events.Album(chats=config["sources"]))
async def on_source_album(event):
    await on_telegram_post(await event.get_chat(), event.messages, event.text)


@bot.on(events.CallbackQuery(chats=ADMIN_ID))
async def on_review_button(event):
    global edit_target
    if event.data == b"done":
        await event.answer()
        return

    action, first_photo_id, photo_count, has_text = event.data.decode().split(":")
    first_photo_id, photo_count = int(first_photo_id), int(photo_count)

    if action == "no":
        await event.edit(buttons=Button.inline("❌ Отклонено", b"done"))
        await event.answer()
    elif action == "edit":
        edit_target = (event.message_id, first_photo_id, photo_count)
        await event.answer()
        await event.respond("Пришлите новый текст поста — он сразу опубликуется.")
    else:
        await event.answer("Публикую…")
        control_message = await event.get_message()
        text = control_message.text.rpartition(SOURCE_MARKER)[0].strip() if has_text == "1" else ""
        await publish(first_photo_id, photo_count, text)
        await event.edit(buttons=Button.inline("✅ Опубликовано", b"done"))


@bot.on(events.NewMessage(chats=ADMIN_ID, incoming=True))
async def on_admin_text(event):
    global edit_target
    if edit_target is None or not event.text:
        return
    control_message_id, first_photo_id, photo_count = edit_target
    edit_target = None
    await publish(first_photo_id, photo_count, event.text)
    await bot.edit_message(ADMIN_ID, control_message_id, buttons=Button.inline("✅ Опубликовано с правками", b"done"))
    await event.reply("Опубликовано.")


# ---------- RSS ----------

def http_get(url):
    request = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def html_to_plain(raw):
    text = re.sub(r"<(br|/p|/div|/li|/h\d)[^>]*>", "\n", raw, flags=re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def entry_image_url(entry):
    for enclosure in entry.get("enclosures", []):
        if enclosure.get("type", "").startswith("image/") and enclosure.get("href"):
            return enclosure["href"]
    for media in entry.get("media_content", []):
        if media.get("url") and media.get("medium", "image") == "image":
            return media["url"]
    content = entry.get("content", [{}])[0].get("value", "")
    match = re.search(r'<img[^>]+src="([^"]+)"', content)
    return match.group(1) if match else None


def load_seen():
    if RSS_SEEN_PATH.exists():
        return json.loads(RSS_SEEN_PATH.read_text(encoding="utf-8"))
    return {}


def save_seen(seen):
    RSS_SEEN_PATH.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")


async def check_feed(feed, seen):
    parsed = feedparser.parse(await asyncio.to_thread(http_get, feed["url"]))
    entries = [e for e in parsed.entries if e.get("id") or e.get("link")]
    feed_seen = seen.get(feed["url"])

    if feed_seen is None:
        # Первый запуск: запоминаем текущие статьи, чтобы не присылать весь архив разом
        seen[feed["url"]] = [e.get("id") or e.get("link") for e in entries]
        save_seen(seen)
        log.info("RSS %s: запомнил %d существующих статей, жду новые", feed["name"], len(entries))
        return

    for entry in reversed(entries):  # в ленте новые сверху; отправляем от старых к новым
        entry_id = entry.get("id") or entry.get("link")
        if entry_id in feed_seen:
            continue

        body = entry.get("content", [{}])[0].get("value") or entry.get("summary", "")
        article = f"{entry.get('title', '')}\n\n{html_to_plain(body)}"[:8000]
        post_text = await rewrite(config["deepseek"]["rss_prompt"], article)

        if post_text is None:
            log.info("RSS %s: пропущено не по теме — %s", feed["name"], entry.get("title"))
        else:
            image_url = entry_image_url(entry)
            with tempfile.TemporaryDirectory() as tmp_dir:
                photo_paths = []
                if image_url:
                    try:
                        suffix = Path(urllib.parse.urlparse(image_url).path).suffix or ".jpg"
                        photo_path = Path(tmp_dir) / f"photo{suffix}"
                        photo_path.write_bytes(await asyncio.to_thread(http_get, image_url))
                        photo_paths = [str(photo_path)]
                    except Exception:
                        log.warning("RSS %s: не удалось скачать картинку %s", feed["name"], image_url)
                try:
                    await send_for_review(post_text, photo_paths, feed["name"], entry.get("link"))
                except Exception:
                    if not photo_paths:
                        raise
                    log.warning("RSS %s: Telegram не принял картинку, отправляю без неё", feed["name"])
                    await send_for_review(post_text, [], feed["name"], entry.get("link"))

        feed_seen.append(entry_id)
        seen[feed["url"]] = feed_seen[-1000:]
        save_seen(seen)


async def rss_loop():
    feeds = config.get("rss", {}).get("feeds") or []
    if not feeds:
        return
    seen = load_seen()
    interval = config["rss"].get("interval_minutes", 15) * 60
    while True:
        for feed in feeds:
            try:
                await check_feed(feed, seen)
            except Exception:
                log.exception("RSS %s: ошибка, попробую в следующий раз", feed["name"])
        await asyncio.sleep(interval)


async def main():
    await user.start()
    await bot.start(bot_token=secrets["bot_token"])
    await user.get_dialogs()  # заполняет кэш, чтобы числовые id из sources распознавались
    log.info("Слушаю источники: %s", config["sources"])
    log.info("RSS-ленты: %s", [f["name"] for f in config.get("rss", {}).get("feeds") or []])
    await asyncio.gather(user.run_until_disconnected(), bot.run_until_disconnected(), rss_loop())


if __name__ == "__main__":
    asyncio.run(main())
