# Hestia PV dashboard: a thin front-end for the write gateway, stdlib only (no Channel Access).
#   docker build -f web/pvdash/Dockerfile -t hestia/pvdash .      (from the repo root)
FROM python:3.12-slim
WORKDIR /app/web/pvdash
COPY web/pvdash/ ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "pv_web.py"]
