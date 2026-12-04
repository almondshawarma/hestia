# Hestia alarm bot. Mount alarms.yaml at /app/alarms.yaml; token/guild via env (.env).
#   docker build -f alarms/Dockerfile -t hestia/alarms alarms
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py .
CMD ["python", "alarm_bot.py", "--config", "/app/alarms.yaml"]
