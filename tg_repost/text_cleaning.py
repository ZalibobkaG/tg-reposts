"""Чистка текста постов: реклама, хэштеги, @упоминания, ссылки на Telegram."""
import re

# Явные пометки рекламы: такие посты пропускаем, не тратя запрос к модели
AD_MARKERS = re.compile(r"erid|#реклама|#промо|#partner|#ad\b|#sponsored|на правах рекламы", re.IGNORECASE)

# Ссылки на Telegram: посты, каналы, приглашения
TG_URL = r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"]*|tg://[^\s<>\"]*"
TG_LINK_TAG = re.compile(rf'<a\s[^>]*href="(?:{TG_URL})"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
TG_BARE_URL = re.compile(TG_URL, re.IGNORECASE)
MENTION = re.compile(r"(?<![\w@./])@\w{4,}")
HASHTAG = re.compile(r"(?<![\w&/])#\w+")
EMPTY_TAG = re.compile(r"<(b|i|u|s|code|em|strong)>\s*</\1>")


def is_marked_as_ad(text):
    return bool(AD_MARKERS.search(text))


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
