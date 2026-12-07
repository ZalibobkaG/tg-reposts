"""Клиенты Telegram.

user — ваш аккаунт, читает каналы-источники.
bot — присылает посты на проверку и публикует их в канал.
"""
from telethon import TelegramClient

from .settings import secrets

user = TelegramClient("data/user", secrets["api_id"], secrets["api_hash"])
bot = TelegramClient("data/bot", secrets["api_id"], secrets["api_hash"])
user.parse_mode = "html"
bot.parse_mode = "html"
