# Hestia alarm bot. Mount alarms.yaml at /app/alarms.yaml; token/guild via env (.env).
# Build from the REPO ROOT: it uses the front-ends' gateway client (bots/gateway_client.py).
#   docker build -f alarms/Dockerfile -t hestia/alarms .
FROM python:3.12-slim
WORKDIR /app
COPY alarms/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alarms/*.py bots/gateway_client.py ./
CMD ["python", "alarm_bot.py", "--config", "/app/alarms.yaml"]
