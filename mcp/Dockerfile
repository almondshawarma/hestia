# Hestia remote MCP (Streamable HTTP, loopback only; `tailscale serve` publishes it).
# Build from the REPO ROOT so the gateway client in bots/ comes along:
#   docker build -f mcp/Dockerfile -t hestia/mcp .
FROM python:3.12-slim
WORKDIR /app
COPY mcp/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bots/gateway_client.py ./bots/
COPY mcp/*.py ./mcp/
ENV PYTHONUNBUFFERED=1
CMD ["python", "mcp/hestia_mcp.py", "--http"]
