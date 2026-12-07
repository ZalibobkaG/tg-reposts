"""Обработка текста через DeepSeek."""
import re

from openai import AsyncOpenAI

from .settings import config, secrets
from .text_cleaning import clean_text

deepseek = AsyncOpenAI(api_key=secrets["deepseek_api_key"], base_url=config["deepseek"]["base_url"])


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
