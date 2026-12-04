# Build from the REPO ROOT so the PV list can be imported from ioc/ (one source of truth):
#   docker build -f web/pvdash/Dockerfile -t hestia/pvdash .
FROM python:3.12-slim
WORKDIR /app
COPY web/pvdash/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ioc/ ./ioc/
COPY web/pvdash/ ./web/pvdash/
WORKDIR /app/web/pvdash
CMD ["python", "pv_web.py"]
