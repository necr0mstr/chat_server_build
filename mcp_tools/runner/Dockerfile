#  Build image:  docker compose up -d --build sandbox-mcp


FROM python:3.12-slim
RUN pip install --no-cache-dir docker
COPY runner.py /app/runner.py
CMD ["python", "-u", "/app/runner.py"]
