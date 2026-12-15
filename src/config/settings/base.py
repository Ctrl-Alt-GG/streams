from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import environ
from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parents[3]

env = environ.FileAwareEnv()
if (env_file := BASE_DIR / ".env").exists():
    environ.Env.read_env(env_file)

ENVIRONMENT = env("ENVIRONMENT", default="development")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
SECRET_KEY = env("DJANGO_SECRET_KEY", default="development-key-not-for-production")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", default="http://localhost:8000")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "accounts.apps.AccountsConfig",
    "django_tailwind_cli",
    "health_check",
    "catalog.apps.CatalogConfig",
]

MIDDLEWARE = [
    # Must run before SecurityMiddleware so untrusted peers cannot spoof X-Forwarded-Proto.
    "config.proxies.TrustedProxyMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    # Answers a locked-out login. django-axes requires it last.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    # First, so that a locked-out login is refused before its password is checked.
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# Failed admin logins lock an account for the address they came from only. Someone who fails on
# purpose with an organizer's username can't lock the organizer out elsewhere, and every address
# gets five tries per account every fifteen minutes. Attempts live in PostgreSQL.
AXES_HANDLER = "axes.handlers.database.AxesDatabaseHandler"
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_CLIENT_IP_CALLABLE = "config.proxies.client_ip_address"
AXES_ENABLE_ADMIN = False
# Reverse proxy IPs or CIDR ranges whose X-Forwarded-For and X-Forwarded-Proto headers are trusted.
TRUSTED_PROXIES = env.list("TRUSTED_PROXIES", default=[])

LANGUAGE_CODE = "hu"
LANGUAGES = [
    ("hu", "Magyar"),
    ("en", "English"),
]
LOCALE_PATHS = [BASE_DIR / "src" / "locale"]
TIME_ZONE = env("TIME_ZONE", default="Europe/Budapest")
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "generated_static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

TAILWIND_CLI_VERSION = "4.1.14"
TAILWIND_CLI_SRC_CSS = "src/catalog/static_src/app.css"
TAILWIND_CLI_DIST_CSS = "catalog/css/app.css"

MEDIAMTX_API_BASE_URL = env("MEDIAMTX_API_BASE_URL", default="https://mediamtx.invalid")
MEDIAMTX_API_USERNAME = env("MEDIAMTX_API_USERNAME", default="")
MEDIAMTX_API_PASSWORD = env("MEDIAMTX_API_PASSWORD", default="")
MEDIAMTX_API_VERIFY_TLS = env.bool("MEDIAMTX_API_VERIFY_TLS", default=True)
MEDIAMTX_API_CA_BUNDLE = env("MEDIAMTX_API_CA_BUNDLE", default="")
MEDIAMTX_API_CONNECT_TIMEOUT = env.float("MEDIAMTX_API_CONNECT_TIMEOUT", default=2.0)
MEDIAMTX_API_READ_TIMEOUT = env.float("MEDIAMTX_API_READ_TIMEOUT", default=5.0)
MEDIAMTX_HLS_PUBLIC_BASE_URL = env(
    "MEDIAMTX_HLS_PUBLIC_BASE_URL", default="https://streams.invalid/hls/"
)
MEDIAMTX_HLS_CAPTURE_BASE_URL = env(
    "MEDIAMTX_HLS_CAPTURE_BASE_URL", default=MEDIAMTX_HLS_PUBLIC_BASE_URL
)
MEDIAMTX_HLS_VERIFY_TLS = env.bool("MEDIAMTX_HLS_VERIFY_TLS", default=MEDIAMTX_API_VERIFY_TLS)
MEDIAMTX_HLS_CA_BUNDLE = env("MEDIAMTX_HLS_CA_BUNDLE", default=MEDIAMTX_API_CA_BUNDLE)
MEDIAMTX_RTMP_PUBLIC_BASE_URL = env(
    "MEDIAMTX_RTMP_PUBLIC_BASE_URL", default="rtmps://streams.invalid"
)

# Polling and thumbnail freshness settings.
MEDIAMTX_RECONCILE_INTERVAL_SECONDS = env.int("MEDIAMTX_RECONCILE_INTERVAL_SECONDS", default=10)
MEDIAMTX_RECONCILE_BUDGET_SECONDS = env.float("MEDIAMTX_RECONCILE_BUDGET_SECONDS", default=6.0)
MEDIAMTX_FRESHNESS_SECONDS = env.int("MEDIAMTX_FRESHNESS_SECONDS", default=25)
MEDIAMTX_SNAPSHOT_RETENTION_SECONDS = env.int("MEDIAMTX_SNAPSHOT_RETENTION_SECONDS", default=3_600)

STREAM_THUMBNAIL_DIR = Path(
    env("STREAM_THUMBNAIL_DIR", default=str(BASE_DIR / "var" / "thumbnails"))
)
STREAM_CAPTURE_TARGETS_FILE = Path(
    env("STREAM_CAPTURE_TARGETS_FILE", default=str(BASE_DIR / "var" / "targets" / "targets.json"))
)
STREAM_THUMBNAIL_CAPTURE_TIMEOUT_SECONDS = env.float(
    "STREAM_THUMBNAIL_CAPTURE_TIMEOUT_SECONDS", default=5.0
)
STREAM_THUMBNAIL_REFRESH_SECONDS = env.int("STREAM_THUMBNAIL_REFRESH_SECONDS", default=60)
STREAM_THUMBNAIL_CACHE_SECONDS = env.int("STREAM_THUMBNAIL_CACHE_SECONDS", default=180)
STREAM_THUMBNAIL_SCAN_SECONDS = env.int("STREAM_THUMBNAIL_SCAN_SECONDS", default=15)
STREAM_THUMBNAIL_CAPTURES_PER_SCAN = env.int("STREAM_THUMBNAIL_CAPTURES_PER_SCAN", default=3)

# Channels not live for this many days leave the directory while keeping their direct URL.
# Set 0 to keep every channel.
STREAM_HIDE_OFFLINE_AFTER_DAYS = env.int("STREAM_HIDE_OFFLINE_AFTER_DAYS", default=14)


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""


def content_security_policy(static_url: str, hls_public_url: str) -> dict[str, list[str]]:
    static_origin = _origin(static_url)
    hls_origin = _origin(hls_public_url)
    return {
        "default-src": [CSP.SELF],
        "base-uri": [CSP.SELF],
        "form-action": [CSP.SELF],
        "frame-ancestors": [CSP.NONE],
        "frame-src": [CSP.NONE],
        "object-src": [CSP.NONE],
        "script-src": [
            CSP.SELF,
            *([static_origin] if static_origin else []),
        ],
        "style-src": [CSP.SELF, *([static_origin] if static_origin else [])],
        "font-src": [CSP.SELF, *([static_origin] if static_origin else [])],
        "img-src": [CSP.SELF, *([static_origin] if static_origin else [])],
        "connect-src": [CSP.SELF, *([hls_origin] if hls_origin else [])],
        "media-src": [CSP.SELF, "blob:", *([hls_origin] if hls_origin else [])],
        "worker-src": [CSP.SELF, "blob:"],
    }


SECURE_CSP = content_security_policy(STATIC_URL, MEDIAMTX_HLS_PUBLIC_BASE_URL)
SECURE_CSP_REPORT_ONLY = {}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} level={levelname} logger={name} message={message}",
            "style": "{",
        }
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "verbose"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}
