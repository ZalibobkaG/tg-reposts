FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py list_chats.py ./
COPY tg_repost/ ./tg_repost/

CMD ["python", "-u", "main.py"]
