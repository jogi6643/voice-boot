# Multi-stage build — final image chhoti rehti hai (Part 11.1)
FROM python:3.11-slim AS builder
WORKDIR /app
# Layer caching: pehle requirements, phir code. Code badalne par
# dependencies dobara install nahi hongi.
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.11-slim
# curl sirf HEALTHCHECK ke liye
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /install /usr/local
WORKDIR /app
COPY ./app ./app
COPY ./mock_backend ./mock_backend
COPY ./mcp_server ./mcp_server
COPY ./data ./data

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
EXPOSE 8000

# Secrets kabhi image mein nahi — env/Secrets Manager se aayenge.
HEALTHCHECK --interval=30s --timeout=3s --start-period=40s \
    CMD curl -f http://localhost:8000/health || exit 1

# Root se mat chalaiye
RUN useradd -u 1000 -m appuser && chown -R appuser:appuser /app
USER 1000

# Voice gateway I/O-bound hai — workers kam, async concurrency zyada.
# WebSocket ke liye --ws websockets aur lamba keep-alive.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "2", "--ws", "websockets", "--timeout-keep-alive", "75"]
