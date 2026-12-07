FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py list_chats.py ./

CMD ["python", "-u", "main.py"]
