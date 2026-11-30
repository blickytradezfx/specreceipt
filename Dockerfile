FROM python:3.13-slim

LABEL org.opencontainers.image.source="https://github.com/blickytradezfx/specreceipt"
LABEL org.opencontainers.image.description="SpecReceipt MCP server: dated receipts of public API and MCP contracts"
LABEL org.opencontainers.image.licenses="MIT"
LABEL io.modelcontextprotocol.server.name="io.github.blickytradezfx/specreceipt"

WORKDIR /app
COPY server/ /app/server/
COPY collector/ /app/collector/
COPY allowlist/ /app/allowlist/

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV SPECRECEIPT_RECEIPTS_BASE=https://blickytradezfx.github.io/specreceipt/receipts

ENTRYPOINT ["python3", "-u", "/app/server/mcp_stdio.py"]
