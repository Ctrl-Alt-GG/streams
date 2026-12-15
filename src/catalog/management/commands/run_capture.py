"""
Isolated thumbnail capture worker.

Runs with `config.settings.capture` (no database, no secrets, no MediaMTX API credentials).
Reads live video targets from `STREAM_CAPTURE_TARGETS_FILE` (mounted read-only) and writes
640x360 WebP frames to `STREAM_THUMBNAIL_DIR` (a bounded tmpfs volume).
"""

import logging
import signal
import threading
from datetime import UTC, datetime
from heapq import nsmallest

from django.conf import settings
from django.core.management.base import BaseCommand

from catalog.services.playback import build_hls_capture_url
from catalog.services.thumbnails import (
    CaptureTarget,
    capture_thumbnail,
    get_thumbnail_mtime,
    prune_thumbnails,
    read_capture_targets,
    thumbnail_needs_refresh,
    write_thumbnail,
)

logger = logging.getLogger(__name__)


def run_capture_pass(
    attempts: dict[str, datetime],
    *,
    now: datetime | None = None,
) -> int:
    """
    Execute one capture scan: prune stale files, rank due live video channels by oldest
    activity (capture or attempt) so broken streams cannot starve healthy ones, and capture
    at most `STREAM_THUMBNAIL_CAPTURES_PER_SCAN` frames.
    """
    current = now or datetime.now(UTC)
    targets = read_capture_targets()
    if targets is None:
        prune_thumbnails(active_ids=None)
        return 0

    active_ids = {target.stream_id for target in targets}
    prune_thumbnails(active_ids=active_ids)

    # Drop in-memory attempt history for streams that are no longer live.
    for stale_id in set(attempts) - active_ids:
        attempts.pop(stale_id, None)

    oldest = datetime.min.replace(tzinfo=UTC)
    due: list[tuple[datetime, str, CaptureTarget]] = []
    for target in targets:
        if not thumbnail_needs_refresh(target.stream_id, now=current):
            continue
        generated = get_thumbnail_mtime(target.stream_id)
        dispatched = attempts.get(target.stream_id)
        activity = max(generated or oldest, dispatched or oldest)
        due.append((activity, target.stream_id, target))

    selected = nsmallest(settings.STREAM_THUMBNAIL_CAPTURES_PER_SCAN, due)
    captured = 0
    for _, stream_id, target in selected:
        attempts[stream_id] = current
        try:
            content = capture_thumbnail(build_hls_capture_url(target.path_name))
        except Exception as error:
            logger.warning(
                "stream_thumbnail_capture_failed stream_id=%s exception=%s message=%s",
                stream_id,
                type(error).__name__,
                error,
            )
            continue
        write_thumbnail(stream_id, content)
        captured += 1
    return captured


class Command(BaseCommand):
    help = "Capture WebP thumbnails for live video streams listed in STREAM_CAPTURE_TARGETS_FILE."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run a single capture scan and exit.",
        )

    def handle(self, *args, **options) -> None:
        attempts: dict[str, datetime] = {}
        if options["once"]:
            run_capture_pass(attempts)
            return

        stop_event = threading.Event()

        def request_stop(signum, _frame) -> None:
            logger.info("capture_worker_stopping signal=%s", signum)
            stop_event.set()

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)

        interval = settings.STREAM_THUMBNAIL_SCAN_SECONDS
        logger.info("capture_worker_started interval_seconds=%s", interval)
        while not stop_event.is_set():
            try:
                run_capture_pass(attempts)
            except Exception:
                logger.exception("capture_worker_iteration_failed")
            stop_event.wait(interval)
        logger.info("capture_worker_stopped")
