## Build command:   docker build -t mcp_tools:latest .

FROM python:3.12-slim

WORKDIR /app

# fastapi is pinned: newer releases reject the ssl_* kwargs that mcpo passes to FastAPI()
RUN pip install --no-cache-dir "pyflakes==4.1.0" "ruff==0.16.9" "mcp>=1.9,<2" "fastapi<0.129" mcpo

COPY server_apps/ /app/server_apps/

ENV MCP_FILES_ROOT=/workspace
EXPOSE 8000

CMD ["sh", "-c", "exec mcpo --host 0.0.0.0 --port 8000 --api-key \"$MCPO_API_KEY\" -- python /app/server.py"]

