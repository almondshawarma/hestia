# Hestia historian (ca2influx). Build from the REPO ROOT, so the PV list can be read from ioc/:
#   docker build -f bridge/Dockerfile -t hestia/bridge .
FROM python:3.12-slim
WORKDIR /app
COPY bridge/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ioc/ ./ioc/
COPY bridge/*.py ./bridge/
WORKDIR /app/bridge
ENV PYTHONUNBUFFERED=1
# Channel Access needs its UDP/TCP ports; run with network_mode: host (see deploy/).
CMD ["python", "ca2influx.py"]
