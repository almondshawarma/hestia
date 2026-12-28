# Hestia write gateway. Build from the REPO ROOT so the PV list can be imported from ioc/:
#   docker build -f gateway/Dockerfile -t hestia/gateway .
FROM python:3.12-slim
WORKDIR /app
COPY gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ioc/ ./ioc/
COPY gateway/*.py ./gateway/
# what each preset's G-code must say; the slicer's image is built from the same files
COPY slicer/presets/ ./slicer/presets/
# shared with the slicer, which isn't root: a new volume takes its permissions from here
RUN mkdir /slice && chmod 1777 /slice
WORKDIR /app/gateway
ENV PYTHONUNBUFFERED=1
CMD ["python", "gateway.py"]
