"""
Settings for the isolated thumbnail capture worker. It decodes video controlled by publishers,
so it receives no database, no site secret key, and no MediaMTX API credentials. It reads the
live video target list mounted read-only from the poller and writes WebP frames to a bounded
thumbnail volume.
"""

from django.core.management.utils import get_random_secret_key

from config.settings.base import *  # noqa: F403

ENVIRONMENT = "production"
DEBUG = False
SECRET_KEY = get_random_secret_key()
# Django's dummy backend refuses every database query.
DATABASES = {}
