"""Точка входа: запускает Telegram-клиентов, прослушивание каналов, проверку постов и RSS."""
import asyncio

from tg_repost import review, rss, telegram_sources
from tg_repost.clients import bot, user
from tg_repost.settings import config, log, secrets


async def main():
    telegram_sources.register()
    review.register()

    await user.start()
    await bot.start(bot_token=secrets["bot_token"])
    await user.get_dialogs()  # заполняет кэш, чтобы числовые id из sources распознавались
    log.info("Слушаю источники: %s", config["sources"])
    log.info("RSS-ленты: %s", [feed["name"] for feed in rss.feeds()])
    await asyncio.gather(user.run_until_disconnected(), bot.run_until_disconnected(), rss.rss_loop())


if __name__ == "__main__":
    asyncio.run(main())
