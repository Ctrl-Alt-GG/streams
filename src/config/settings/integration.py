"""
For tests that need PostgreSQL as deployed: concurrent writes, advisory locks between processes,
and migrations of existing rows (`manage.py test catalog --tag integration`).
DATABASE_URL names a server the tests may create a test database on.
"""

from config.settings import base
from config.settings.test import *  # noqa: F403

DATABASES = {"default": base.env.db("DATABASE_URL")}
