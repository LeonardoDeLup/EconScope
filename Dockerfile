# syntax=docker/dockerfile:1

ARG PYTHON_VERSION=3.11
FROM python:${PYTHON_VERSION}-slim

LABEL org.opencontainers.image.title="EconScope" \
      org.opencontainers.image.source="https://github.com/PenguinsAreSuperCool/EconScope" \
      org.opencontainers.image.licenses="MIT"

# Build dependencies for gevent and psycopg2
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    python3-dev \
    libev-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /code

# Install dependencies first so this layer caches independently of source changes
COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

# Mount point for the SQLite volume.
RUN mkdir -p /data

ENV FLASK_APP=econscope.app:app \
    PYTHONPATH=/code \
    PYTHONUNBUFFERED=1

# Application source.
# NOTE: configuration is supplied at runtime via environment variables
COPY econscope/ ./econscope/
COPY README.md LICENSE ./

COPY docker-entrypoint.sh /code/docker-entrypoint.sh
RUN chmod +x /code/docker-entrypoint.sh

# NOTE: runs as root because the Fly.io volume mounted at /data is root-owned.

VOLUME ["/data"]
EXPOSE 8080

CMD ["/code/docker-entrypoint.sh"]
