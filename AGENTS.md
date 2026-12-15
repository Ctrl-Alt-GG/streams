# AGENTS.md: Ctrl-Alt-GG Streams

> Canonical guide for AI coding agents working on this repository.
> See [README.md](README.md) for deployment and operator setup.

## 1. What this repo is

**Ctrl-Alt-GG Streams** is a network-private live stream directory for an external
MediaMTX server on the Ctrl-Alt-GG LAN. Attendees browse live video and audio channels,
watch HLS streams in-browser with bundled `hls.js`, and configure OBS Studio or FFmpeg
with the client-side publishing guide.

Bilingual: Hungarian (`hu`) is the default, English (`en`) is secondary.

## 2. Architecture and stack

| Layer | Technology / Source of Truth |
|---|---|
| Web & Admin | Django 6 + Gunicorn + WhiteNoise (`pyproject.toml`) |
| JSON API & OpenAPI | `django-ninja` + Pydantic v2 (`src/catalog/api/endpoints.py`) |
| Database & Lockouts | PostgreSQL 18 (`Stream`, `BlockedPath`, `PollerStatus`, `django-axes` database handler) |
| Polling | Standalone `manage.py run_poller` loop (`src/catalog/management/commands/run_poller.py`) |
| Thumbnail Capture | Isolated `manage.py run_capture` worker using PyAV/FFmpeg + Pillow writing raw WebP files to a bounded tmpfs volume |
| Frontend | Tailwind CSS v4, self-hosted Inter & JetBrains Mono, HTMX + Idiomorph, `hls.js` (`package.json`) |
| JS Testing | Vitest + `happy-dom` (`vitest.config.mjs`, `scripts/*.test.js`) |
| Container Stack | Single OCI image (`docker/Dockerfile`) running 5 Compose services (`compose.yaml`): `postgres`, `setup`, `web`, `poller`, `capture` |

Do not re-introduce RabbitMQ, Celery, Redis, or DRF.

## 3. Repository layout

- `src/config/`: Django entry points, `urls.py`, `gunicorn.py`, `proxies.py` (CIDR-aware
  `TRUSTED_PROXIES` and `TrustedProxyMiddleware`), and `settings/` (`base`, `production`,
  `development`, `capture`, `test`, `integration`).
- `src/accounts/`: Custom `User` model and admin registration.
- `src/catalog/`:
  - `models.py`: `Stream` (editorial fields vs poller-owned live fields), `BlockedPath`, `PollerStatus`.
  - `admin.py`: Stream list actions (`hide_streams`, `unhide_streams`, on-demand `delete_absent_streams`).
  - `views.py` / `urls.py`: HTML pages, HTMX fragments (`/catalog-fragment/`, `/streams/<id>/meta/`), and `os.stat()`-backed conditional `/streams/<id>/thumbnail/` endpoint.
  - `api/endpoints.py`: `django-ninja` endpoints (`GET /api/v1/streams/`, `GET|PATCH /api/v1/streams/<uuid>/`, `GET /api/v1/tutorial/`) and staff-only OpenAPI schema at `/api/schema/`.
  - `services/`: `mediamtx.py`, `observations.py`, `media.py`, `playback.py`, `locks.py`, `reconciliation.py`, `streams.py`, `thumbnails.py`, `catalog.py`.
  - `management/commands/`: `run_poller.py` and `run_capture.py`.
  - `templatetags/catalog_markdown.py`: CommonMark rendering sanitized via `nh3.clean`.
  - `static_src/app.css`, `static/catalog/`, `templates/catalog/`.
- `src/locale/hu/LC_MESSAGES/django.po`: Hungarian translations (compiled to `.mo` at build time).
- `scripts/`: `copy-assets.mjs` (bundles npm vendor JS/fonts into `generated_static/`) and Vitest tests.

## 4. Security invariants

- **Capture worker isolation:** `capture` decodes untrusted publisher video. It MUST run with
  `DJANGO_SETTINGS_MODULE=config.settings.capture` (`DATABASES = {}`), on its own `capture_egress`
  network with no connectivity to `postgres`, `web`, or `poller`, mounting `capture_targets`
  read-only and `thumbnails` (64 MB tmpfs) read-write.
- **PyAV hardening:** `capture_thumbnail()` in `src/catalog/services/thumbnails.py` must always
  validate `http`/`https` schemes and pass `protocol_whitelist`, `tls_verify`, `max_pixels`,
  `threads`, `probesize`, and `analyzeduration` directly into `av.open(..., options=...)` alongside
  codec context and decoded-frame pixel limits.
- **Markdown sanitization:** Never pass raw `markdown-it-py` output to `mark_safe`. All stream
  descriptions must pass through `nh3.clean` with an explicit tag/attribute/scheme allowlist
  (`http`, `https`, `mailto`) and `link_rel="noopener noreferrer"`.
- **Strict CSP:** `content_security_policy()` in `src/config/settings/base.py` forbids inline
  scripts, inline styles, `eval`, frames, and `data:` image URIs. Never add inline `<script>` or
  `<style>` blocks, and keep `htmx-config` set with `includeIndicatorStyles: false` and
  `allowEval: false`.
- **Proxy trust:** `TrustedProxyMiddleware` must remain first in `MIDDLEWARE` so untrusted peers
  cannot spoof `X-Forwarded-Proto` to bypass HTTPS redirects on `/admin/`.
- **Admin writes:** `Stream.save_overlay()` writes only changed editorial fields so concurrent
  poller updates are never clobbered. `delete_absent_streams` queries MediaMTX directly on demand.

## 5. Development and checks

```sh
uv sync --frozen
npm ci
npm run build:assets
export DJANGO_SETTINGS_MODULE=config.settings.development
uv run python manage.py migrate
uv run python manage.py compilemessages -l hu
uv run python manage.py tailwind --settings=config.settings.development build --force
uv run python manage.py runserver
```

Run all checks before handing off:

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check --settings=config.settings.development
uv run python manage.py makemigrations --check --dry-run --settings=config.settings.development
uv run python manage.py test catalog --settings=config.settings.test
npm test
```

Integration tests require PostgreSQL (`--tag integration --settings=config.settings.integration`),
and browser tests require Playwright Chromium (`STREAMS_BROWSER_TESTS=1 --tag browser`).

## 6. Prose and i18n rules

- Write natural, concise prose in both Hungarian and English. Hungarian uses informal *te*.
- Never emit em dashes, en dashes, Unicode ellipsis characters, or curly quotes in copy,
  translations, comments, docs, or commit messages. Use plain ASCII `-`, `...`, `'`, and `"`.
- Keep terminology consistent in `django.po` (`Streamkulcs`, `csatorna`, `Közvetítések`).
  Whenever you add or remove a translated string, update `src/locale/hu/LC_MESSAGES/django.po`
  and prune any unused `msgid`s.

## 7. Do-not-touch / generated paths

- `generated_static/**` (except `.gitkeep`), `staticfiles/**`, `node_modules/**`, `.venv/**`,
  `data/**`, `var/**`, `*.mo`.
