"""Standalone polling worker that reconciles MediaMTX paths into PostgreSQL."""

import logging
import signal
import threading

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from catalog.services.reconciliation import reconcile_media_server

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Poll MediaMTX on a fixed interval and persist live stream status to PostgreSQL."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run a single poll cycle and exit.",
        )

    def handle(self, *args, **options) -> None:
        if options["once"]:
            close_old_connections()
            reconcile_media_server()
            return

        stop_event = threading.Event()

        def request_stop(signum, _frame) -> None:
            logger.info("poller_stopping signal=%s", signum)
            stop_event.set()

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)

        interval = settings.MEDIAMTX_RECONCILE_INTERVAL_SECONDS
        logger.info("poller_started interval_seconds=%s", interval)
        while not stop_event.is_set():
            close_old_connections()
            try:
                reconcile_media_server()
            except Exception:
                logger.exception("poller_iteration_failed")
            stop_event.wait(interval)
        logger.info("poller_stopped")
