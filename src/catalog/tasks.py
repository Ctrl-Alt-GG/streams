import logging
from datetime import UTC, datetime
from heapq import nsmallest
from itertools import batched

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings

from catalog.models import Stream
from catalog.services.observations import read_observation
from catalog.services.playback import build_hls_capture_url
from catalog.services.reconciliation import reconcile_media_server
from catalog.services.thumbnails import (
    capture_thumbnail,
    delete_thumbnails,
    desired_thumbnail_kind,
    due_thumbnails,
    get_thumbnail,
    record_dispatch,
    thumbnail_lock,
    thumbnail_needs_refresh,
    write_thumbnail,
)

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="catalog.tasks.refresh_mediamtx_snapshot",
    ignore_result=True,
    acks_late=True,
)
def refresh_mediamtx_snapshot(self) -> str:
    return reconcile_media_server()


@shared_task(
    name="catalog.tasks.refresh_stream_thumbnail",
    ignore_result=True,
    acks_late=True,
)
def refresh_stream_thumbnail(stream_id: str, path_name: str, media_kind: str) -> str:
    """
    Captures a frame of a live video stream. This runs on the capture worker, which decodes
    video that any publisher controls and therefore has no database: the stream's details come
    with the task.
    """
    with thumbnail_lock(stream_id) as acquired:
        if not acquired:
            return "locked"
        observation = read_observation()
        if observation is None:
            return "retained" if get_thumbnail(stream_id) is not None else "fallback"
        desired_kind = desired_thumbnail_kind(observation, path_name, media_kind)
        if desired_kind != "frame":
            delete_thumbnails([stream_id])
            return desired_kind
        if not thumbnail_needs_refresh(stream_id):
            return "fresh"

        try:
            content = capture_thumbnail(build_hls_capture_url(path_name))
        except SoftTimeLimitExceeded:
            raise
        except Exception as error:
            logger.warning(
                "stream_thumbnail_capture_failed stream_id=%s exception=%s message=%s",
                stream_id,
                type(error).__name__,
                error,
            )
        else:
            observation = read_observation()
            if observation is not None:
                desired_kind = desired_thumbnail_kind(observation, path_name, media_kind)
                if desired_kind != "frame":
                    delete_thumbnails([stream_id])
                    return desired_kind
                write_thumbnail(stream_id, content)
                return "captured"

        thumbnail = get_thumbnail(stream_id)
        return "retained" if thumbnail is not None else "fallback"


@shared_task(
    name="catalog.tasks.refresh_stream_thumbnails",
    ignore_result=True,
    acks_late=True,
)
def refresh_stream_thumbnails() -> str:
    """Give each due video a turn, even when earlier tasks failed or expired."""
    observation = read_observation()
    if observation is None:
        return "queued:0"
    now = datetime.now(UTC)

    def candidates():
        records = Stream.objects.order_by().only("id", "path_name", "media_kind")
        batch_size = 256
        for batch in batched(records.iterator(chunk_size=batch_size), batch_size, strict=False):
            videos = {}
            cleanup = []
            for stream in batch:
                if (
                    desired_thumbnail_kind(observation, stream.path_name, stream.media_kind)
                    == "frame"
                ):
                    videos[str(stream.pk)] = stream
                else:
                    cleanup.append(stream.pk)
            delete_thumbnails(cleanup)
            for activity, stream_id in due_thumbnails(videos, now):
                yield activity, stream_id, videos[stream_id]

    selected = nsmallest(settings.STREAM_THUMBNAIL_CAPTURES_PER_SCAN, candidates())
    for _, stream_id, stream in selected:
        refresh_stream_thumbnail.apply_async(
            args=(stream_id, stream.path_name, stream.media_kind),
            expires=settings.STREAM_THUMBNAIL_TASK_EXPIRES_SECONDS,
        )
        record_dispatch(stream_id, now, len(observation.paths))
    return f"queued:{len(selected)}"
