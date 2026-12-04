FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py .
# vendor drivers (tv_ioc.py imports drivers.tv); *.py above doesn't descend into packages
COPY drivers/ drivers/
# EPICS Channel Access needs its UDP/TCP ports; run with network_mode: host (see compose).
CMD ["python", "puck_ioc.py"]
