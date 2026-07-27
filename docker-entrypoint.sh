#!/bin/sh
set -e

cd /code

echo "Running database migrations..."
python3 -m flask db upgrade || echo "WARNING: migrations failed or none to apply; continuing"

echo "Starting EconScope..."
exec gunicorn econscope.app:app \
    --bind "0.0.0.0:${PORT:-8080}" \
    --timeout 180 \
    --worker-class gevent \
    --workers "${WEB_CONCURRENCY:-1}" \
    --worker-connections 1000 \
    --access-logfile - \
    --error-logfile -
