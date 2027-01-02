# syntax=docker/dockerfile:1

FROM denoland/deno:bin AS deno_bin

FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    DOWNLOAD_DIR=/tmp/darki_grab_jobs

# Install FFmpeg and CA certificates (required for remuxing, MP3 conversion, and HTTPS)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy Deno binary (used by yt-dlp for JS runtime challenges)
COPY --from=deno_bin /deno /usr/local/bin/deno

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app.py ./

# Run as non-root user
RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /tmp/darki_grab_jobs \
    && chown -R appuser:appuser /app /tmp/darki_grab_jobs
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
