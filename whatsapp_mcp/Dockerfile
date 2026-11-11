# Motore neonize. Usata dall'add-on Home Assistant e da docker compose.
# Debian (glibc) perché neonize distribuisce pacchetti manylinux.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    WA_BACKEND=neonize

WORKDIR /app
COPY pyproject.toml ./
COPY wamcp ./wamcp
RUN pip install ".[neonize]"

VOLUME /data
EXPOSE 8099
CMD ["whatsapp-mcp"]
