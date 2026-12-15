import atexit
import shutil
import tempfile
from pathlib import Path

from config.settings.base import *  # noqa: F403

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

_TEST_VAR_DIR = Path(tempfile.mkdtemp(prefix="streams-test-"))
atexit.register(shutil.rmtree, _TEST_VAR_DIR, ignore_errors=True)
STREAM_THUMBNAIL_DIR = _TEST_VAR_DIR / "thumbnails"
STREAM_CAPTURE_TARGETS_FILE = _TEST_VAR_DIR / "targets" / "targets.json"
