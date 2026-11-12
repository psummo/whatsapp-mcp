# Motore browser: WhatsApp Web in Chromium headless guidato da Playwright.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DATA_DIR=/data \
    WA_BACKEND=browser

# libatomic1: serve al programma Node incluso in Playwright (assente in python:slim).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY wamcp ./wamcp
RUN pip install ".[browser]" \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

VOLUME /data
EXPOSE 8099
CMD ["whatsapp-mcp"]
