"""Настройки из config.yaml и secrets.yaml, общий логгер."""
import logging
from pathlib import Path

import yaml

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("tg-repost")

config = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
secrets = yaml.safe_load(Path("secrets.yaml").read_text(encoding="utf-8"))

ADMIN_ID = config["admin_id"]
TARGET_CHANNEL = config["target_channel"]

# Куда бот присылает посты на проверку: группа, если указана, иначе личка админа
REVIEW_CHAT = config.get("review_group_id") or ADMIN_ID
