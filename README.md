# Streams

Network-private Django directory for live video and audio streams served by an external
MediaMTX deployment. Catalog pages, publishing guidance, playback URLs, and read-only API
endpoints are anonymous and require a private ingress, VPN, or equivalent network boundary.
Staff-only API writes (`PATCH /api/v1/streams/<uuid>/`) and the OpenAPI schema (`/api/schema/`)
use the authenticated Django admin session.

## Architecture

The stack deploys from a single OCI image (`ghcr.io/<owner>/streams`) as five Compose services
(four long-running containers):

- **postgres**: PostgreSQL 18 storing channels, hidden paths, poller health, and `django-axes`
  admin login lockout attempts. Attached only to the internal `backend` network.
- **setup**: One-shot container running `manage.py migrate --noinput`.
- **web**: Gunicorn WSGI server serving HTML pages, HTMX fragments, JSON API, WhiteNoise static
  assets, and read-only WebP thumbnails from a shared 64 MB `tmpfs` volume.
- **poller**: Runs `manage.py run_poller`, polling MediaMTX every 10 seconds within a 6-second
  budget, updating PostgreSQL atomically, and publishing the live video target list to a shared
  1 MB `tmpfs` volume.
- **capture**: Runs `manage.py run_capture` with `config.settings.capture` (no database, no site
  secret key, no MediaMTX API credentials) on an isolated `capture_egress` network with no route
  to `postgres`, `web`, or `poller`. Reads live targets read-only and writes 640x360 WebP frames
  to the `thumbnails` volume using hardened PyAV/FFmpeg options (`protocol_whitelist`, `tls_verify`,
  `max_pixels`, single-threaded decode).

MediaMTX 1.21 or newer is required. A missing `available` field is reported as an upstream schema
error while retaining the last successful snapshot. Invalid or overlong publisher paths are
skipped.

Stream records and URLs survive disconnects. Organizers can feature a live channel on the
homepage, hide channels from the directory (hiding does not restrict playback at MediaMTX), or
delete channels with the admin list action. Deleting streams queries MediaMTX directly on demand
and removes only channels that MediaMTX no longer reports as active or configured. Channels not
live for `STREAM_HIDE_OFFLINE_AFTER_DAYS` days (14 by default, 0 keeps all) leave the directory
list while keeping their direct URL.

## Static assets and frontend

Static assets use WhiteNoise with a compressed hashed manifest. The image builds frontend vendor
bundles (`hls.js`, `htmx.org`, `idiomorph`, self-hosted Inter and JetBrains Mono variable fonts),
compiles Hungarian translations, builds Tailwind CSS v4, and runs `collectstatic`. Route the
entire application origin, including `/static/`, to the `web` container.

Both video and audio streams play through the bundled `hls.js` player without embedding upstream
HTML. The Content-Security-Policy blocks frames, inline scripts, inline styles, `eval`, and
`data:` images. Catalog and channel pages refresh smoothly in place every 10 seconds with HTMX
and Idiomorph, updating live thumbnails automatically without reloading the page or interrupting
active video/audio playback.

## Local development

Copy `.env.example` to `.env` and set your credentials, hostnames, and MediaMTX endpoints. All
entry points default to production settings; select `config.settings.development` locally.

```sh
uv sync --frozen
npm ci
npm run build:assets
export DJANGO_SETTINGS_MODULE=config.settings.development
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py compilemessages -l hu
uv run python manage.py tailwind --settings=config.settings.development build --force
uv run python manage.py collectstatic --noinput
uv run python manage.py runserver
```

Outside Compose, run the poller and capture worker in separate terminals as the same OS user
as the web server. Only the owner can read the capture target list and thumbnail files.

```sh
uv run python manage.py run_poller
DJANGO_SETTINGS_MODULE=config.settings.capture uv run python manage.py run_capture
```

## Reverse proxy and security

The host reverse proxy must terminate TLS and forward `X-Forwarded-Proto` and `X-Forwarded-For`.
The web container publishes port `8000` on loopback (`127.0.0.1:8000`) and reaches the host proxy
through the fixed Compose bridge gateway `172.31.241.1` (`TRUSTED_PROXIES`, which accepts single
IPs and CIDR ranges).

`TrustedProxyMiddleware` strips `X-Forwarded-Proto` from any direct peer outside `TRUSTED_PROXIES`
so unencrypted peers cannot bypass HTTPS redirects on `/admin/`, and logs a warning if an
untrusted peer sends `X-Forwarded-For`.

Failed admin logins are limited by `django-axes` per username and client IP (5 failures lock that
username for that IP for 15 minutes), stored in PostgreSQL.

For additional defense in depth on the host firewall, restrict egress from the `capture_egress`
Docker bridge so the `capture` container can reach only the MediaMTX HLS host and port.

## Internal access

Other services on the same host (such as Ctrl-Alt-GG Signage) should prefer the public HTTPS API
(`https://streams.example.com/api/v1`). To reach `web` over an internal Docker network instead:

1. Create a shared network with `docker network create streams-internal`, and attach `web` to it
   in `compose.override.yaml`:

   ```yaml
   services:
     web:
       networks:
         default:
         backend:
         streams-internal:
           aliases: [streams-web]
   networks:
     streams-internal:
       external: true
   ```

2. Add `streams-web` to `DJANGO_ALLOWED_HOSTS`.
3. Set `DJANGO_SECURE_REDIRECT_EXEMPT=^api/v1/,^streams/[^/]+/thumbnail/` so API and thumbnail
   requests answer over plain HTTP while `/admin/` still redirects to HTTPS.

## Checks

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check --settings=config.settings.development
uv run python manage.py makemigrations --check --dry-run --settings=config.settings.development
uv run python manage.py test catalog --settings=config.settings.test
npm test
```

PostgreSQL integration tests (concurrent writes, advisory locks, and migrations):

```sh
DATABASE_URL=postgres://streams:streams@localhost:5432/streams \
  uv run python manage.py test catalog --tag integration --settings=config.settings.integration
```

Headless Chromium browser tests (requires `uv run playwright install chromium` and built assets):

```sh
STREAMS_BROWSER_TESTS=1 uv run python manage.py test catalog --tag browser --settings=config.settings.test
```

CI also runs `manage.py check --deploy --fail-level WARNING` with production settings.
