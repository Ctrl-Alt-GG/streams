# Unified image for web, setup, poller, and capture services.
# Compose selects each container's entrypoint via `command:`.

FROM node:24-slim AS assets

WORKDIR /build

COPY package.json package-lock.json ./
COPY scripts/copy-assets.mjs ./scripts/copy-assets.mjs
RUN npm ci --omit=dev --ignore-scripts \
    && npm run build:assets


FROM python:3.14-slim

LABEL org.opencontainers.image.description="Ctrl-Alt-GG Streams: network-private Django stream directory, MediaMTX poller, and isolated HLS thumbnail capture worker."

ENV DJANGO_SETTINGS_MODULE=config.settings.production \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1

WORKDIR /app

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && apt-get update \
    && apt-get install --yes --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir uv==0.12.3

COPY pyproject.toml uv.lock README.md ./
RUN uv export --frozen --no-dev --no-emit-project --output-file /tmp/requirements.txt \
    && uv pip install --system --require-hashes --no-cache \
        --python /usr/local/bin/python --requirement /tmp/requirements.txt \
    && python -m pip uninstall --yes uv \
    && rm -rf /root/.cache /tmp/requirements.txt

COPY manage.py ./
COPY src ./src
COPY --from=assets /build/generated_static ./generated_static

RUN python manage.py compilemessages -l hu --settings=config.settings.base \
    && python manage.py tailwind --settings=config.settings.base build --force \
    && python manage.py collectstatic --noinput --settings=config.settings.base \
    && rm -rf .django_tailwind_cli

USER 10001:10001
EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--config", "python:config.gunicorn"]
