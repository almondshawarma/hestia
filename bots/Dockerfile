# Hestia Discord bot. Mount policy.yaml at /app/policy.yaml; token via env (HESTIA_DISCORD_TOKEN).
#   docker build -f bots/Dockerfile -t hestia/bot bots
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py .
CMD ["python", "hestia_bot.py"]
