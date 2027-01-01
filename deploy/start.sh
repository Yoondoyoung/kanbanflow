#!/bin/sh
# Container entry point: back up, migrate, serve, all as the unprivileged `app` user.
set -eu

if [ "$(id -u)" = 0 ]; then
    mkdir -p /data
    chown -R app:app /data
    exec setpriv --reuid=app --regid=app --init-groups --inh-caps=-all --bounding-set=-all \
        sh "$0"
fi

export HOME=/tmp
python -m app.backup
alembic upgrade head
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
