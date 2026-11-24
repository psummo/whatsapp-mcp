# Motore browser: WhatsApp Web in Chromium headless guidato da Playwright.

# --- whisper.cpp (trascrizione locale dei vocali), compilato per la CPU che costruisce l'add-on.
# Su Raspberry Pi 4 questa fase richiede circa 10-15 minuti la prima volta.
FROM python:3.12-slim AS whisper
ARG WHISPER_VERSION=v1.9.5
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# -j2: con piu' processi in parallelo la compilazione puo' esaurire la RAM di un Pi da 4 GB.
RUN git clone --depth 1 --branch "${WHISPER_VERSION}" https://github.com/ggml-org/whisper.cpp /src \
 && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
      -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF \
 && cmake --build /build -j2 --config Release --target whisper-cli \
 && strip /build/bin/whisper-cli

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DATA_DIR=/data \
    WA_BACKEND=browser

# libatomic1: serve al programma Node incluso in Playwright (assente in python:slim).
# libgomp1: thread di whisper.cpp. opus-tools: converte i vocali (ogg/opus) in wav per whisper.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 libgomp1 opus-tools \
 && rm -rf /var/lib/apt/lists/*

COPY --from=whisper /build/bin/whisper-cli /usr/local/bin/whisper-cli

WORKDIR /app
COPY pyproject.toml ./
COPY wamcp ./wamcp
RUN pip install ".[browser]" \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*
# Motori alternativi (opzione browser_engine). Non bloccano la build: se uno non si
# installa su questa piattaforma, all'avvio l'add-on lo segnala nel log e usa Chromium.
RUN playwright install --with-deps firefox \
      || echo "ATTENZIONE: Firefox non installato, browser_engine=firefox usera' Chromium"; \
    playwright install --with-deps webkit \
      || echo "ATTENZIONE: WebKit non installato, browser_engine=webkit usera' Chromium"; \
    rm -rf /var/lib/apt/lists/*

VOLUME /data
EXPOSE 8099
CMD ["whatsapp-mcp"]
