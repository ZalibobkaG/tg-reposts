"""Чтение RSS-лент из config.yaml (rss.feeds) и отправка новых статей на проверку."""
import asyncio
import html
import json
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

import feedparser

from .ai import rewrite
from .review import send_for_review
from .settings import config, log

RSS_SEEN_PATH = Path("data/rss_seen.json")
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tg-repost RSS reader)"}


def feeds():
    return (config.get("rss") or {}).get("feeds") or []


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


async def download_image(url, tmp_dir):
    suffix = Path(urllib.parse.urlparse(url).path).suffix or ".jpg"
    path = Path(tmp_dir) / f"photo{suffix}"
    path.write_bytes(await asyncio.to_thread(http_get, url))
    return str(path)


async def send_entry(feed, entry, post_text):
    image_url = entry_image_url(entry)
    with tempfile.TemporaryDirectory() as tmp_dir:
        photo_paths = []
        if image_url:
            try:
                photo_paths = [await download_image(image_url, tmp_dir)]
            except Exception:
                log.warning("RSS %s: не удалось скачать картинку %s", feed["name"], image_url)
        try:
            await send_for_review(post_text, photo_paths, feed["name"], entry.get("link"))
        except Exception:
            if not photo_paths:
                raise
            log.warning("RSS %s: Telegram не принял картинку, отправляю без неё", feed["name"])
            await send_for_review(post_text, [], feed["name"], entry.get("link"))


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
            await send_entry(feed, entry, post_text)

        feed_seen.append(entry_id)
        seen[feed["url"]] = feed_seen[-1000:]
        save_seen(seen)


async def rss_loop():
    if not feeds():
        return
    seen = load_seen()
    interval = config["rss"].get("interval_minutes", 15) * 60
    while True:
        for feed in feeds():
            try:
                await check_feed(feed, seen)
            except Exception:
                log.exception("RSS %s: ошибка, попробую в следующий раз", feed["name"])
        await asyncio.sleep(interval)
