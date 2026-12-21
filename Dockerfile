# ---- build stage: has a compiler so native wheels (e.g. TgCrypto) can be built if no wheel exists ----
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN pip install -r requirements.txt

# ---- runtime stage: no compiler, non-root user ----
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

# ffmpeg is required by py-tgcalls / yt-dlp to decode media into the voice chat
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 botuser

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY --chown=botuser:botuser . .
RUN mkdir -p /app/downloads && chown botuser:botuser /app/downloads

USER botuser
# Render injects $PORT; the health server in bot.py binds to it (default 10000).
EXPOSE 10000
CMD ["python", "bot.py"]
