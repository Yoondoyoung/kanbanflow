FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 UV_SYSTEM_PYTHON=1 PATH=/srv/.venv/bin:$PATH
WORKDIR /srv

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY deploy/start.sh ./start.sh

RUN useradd --system --user-group --uid 10001 --no-create-home app

# Starts as root only to hand the mounted /data to `app`; see start.sh.
CMD ["sh", "start.sh"]
