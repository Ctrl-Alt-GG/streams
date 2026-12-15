"""Cross-process advisory locking using PostgreSQL, with a thread lock fallback for SQLite."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection

_RECONCILE_LOCK_KEY = 0x53545245414D53  # "STREAMS"
_LOCAL_RECONCILE_LOCK = threading.Lock()


@contextmanager
def reconcile_lock() -> Iterator[bool]:
    """
    Hold an exclusive non-blocking lock while polling MediaMTX.

    On PostgreSQL this uses a session advisory lock that automatically releases if the worker
    process dies. On SQLite (local tests) it falls back to an in-process thread lock.
    """
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [_RECONCILE_LOCK_KEY])
            acquired = bool(cursor.fetchone()[0])
        try:
            yield acquired
        finally:
            if acquired:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [_RECONCILE_LOCK_KEY])
        return

    acquired = _LOCAL_RECONCILE_LOCK.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _LOCAL_RECONCILE_LOCK.release()
