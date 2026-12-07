# Первый вход в аккаунт по QR-коду и вывод id групп и каналов для config.yaml
import asyncio
import getpass
from pathlib import Path

import qrcode
import yaml
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

secrets = yaml.safe_load(Path("secrets.yaml").read_text(encoding="utf-8"))


async def main():
    client = TelegramClient("data/user", secrets["api_id"], secrets["api_hash"])
    await client.connect()

    if not await client.is_user_authorized():
        qr_login = await client.qr_login()
        while True:
            qr_code = qrcode.QRCode(border=1)
            qr_code.add_data(qr_login.url)
            qr_code.print_ascii(tty=True)
            print("Telegram на телефоне → Настройки → Устройства → Подключить устройство → отсканируйте QR.")
            print("Код обновляется примерно раз в 30 секунд.\n")
            try:
                await qr_login.wait()
                break
            except asyncio.TimeoutError:
                await qr_login.recreate()
            except SessionPasswordNeededError:
                await client.sign_in(password=getpass.getpass("Облачный пароль (двухэтапная проверка): "))
                break

    me = await client.get_me()
    print(f"\nВход выполнен. Ваш id (admin_id, если бот должен писать этому же аккаунту): {me.id}\n")
    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            print(f"{dialog.id}\t{dialog.name}")

    await client.disconnect()


asyncio.run(main())
