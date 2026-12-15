"""
MediaMTX polling and PostgreSQL reconciliation.

Each poll fetches active and configured paths within `MEDIAMTX_RECONCILE_BUDGET_SECONDS`,
persists live status and track metadata atomically into PostgreSQL without touching editorial
fields (`display_name`, `description`, `is_featured`), and writes the live video target file
consumed read-only by the isolated `capture` worker.
"""

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Literal

import httpx
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from pydantic import ValidationError

from catalog.models import BlockedPath, PollerStatus, Stream
from catalog.services.locks import reconcile_lock
from catalog.services.media import effective_media_kind, media_kind_from_tracks
from catalog.services.mediamtx import (
    ActivePath,
    ConfiguredPath,
    MediaMTXClient,
    MediaMTXSchemaError,
)
from catalog.services.observations import (
    FailureReason,
    Observation,
    PathObservation,
    serialize_tracks,
    utc_now,
)
from catalog.services.playback import is_safe_path
from catalog.services.thumbnails import CaptureTarget, write_capture_targets

logger = logging.getLogger(__name__)

ReconcileOutcome = Literal["refreshed", "locked", "failed"]

# MediaMTX configuration entries that only hold defaults for other paths.
SETTINGS_PATHS = frozenset({"all", "all_others"})


def failure_reason(error: Exception) -> FailureReason:
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return "auth" if error.response.status_code in {401, 403} else "server"
    if isinstance(error, httpx.TransportError):
        return "transport"
    if isinstance(error, MediaMTXSchemaError | ValidationError):
        return "schema"
    return "unknown"


def observe(
    active_paths: list[ActivePath], configured_paths: list[ConfiguredPath], observed_at: datetime
) -> Observation:
    """Build a snapshot of catalog paths from MediaMTX active and configured path lists."""
    active_by_name = {path.name: path for path in active_paths}
    names = set(active_by_name)
    names.update(
        path.name
        for path in configured_paths
        if not path.name.startswith("~") and path.name not in SETTINGS_PATHS
    )
    excluded = set(BlockedPath.objects.values_list("path_name", flat=True))
    names.difference_update(excluded)
    unsafe_names = {name for name in names if not is_safe_path(name)}
    if unsafe_names:
        logger.warning("mediamtx_unsafe_paths_skipped count=%d", len(unsafe_names))
    names.difference_update(unsafe_names)

    paths = {}
    for name in sorted(names):
        path = active_by_name.get(name)
        paths[name] = (
            PathObservation(
                available=path.available,
                online=path.online,
                tracks=tuple(path.tracks2),
            )
            if path
            else PathObservation(available=False, online=False)
        )
    return Observation(observed_at=observed_at, paths=paths)


def record_observation(
    observation: Observation, *, started_at: datetime | None = None
) -> list[CaptureTarget]:
    """
    Persist an observation into PostgreSQL atomically: create missing channels, update only
    changed observed fields (`media_kind`, `is_live`, `online`, `tracks`), advance `last_seen_at`
    for live channels, and update `PollerStatus`. Never touches organizer editorial fields.
    """
    observed_names = list(observation.paths)
    kinds = {name: media_kind_from_tracks(path.tracks) for name, path in observation.paths.items()}
    serialized_tracks = {
        name: serialize_tracks(path.tracks) for name, path in observation.paths.items()
    }
    live_names = [name for name, path in observation.paths.items() if path.available]
    live_targets: list[CaptureTarget] = []

    with transaction.atomic():
        query = Q(is_live=True)
        if observed_names:
            query |= Q(path_name__in=observed_names)
        existing_records = list(
            Stream.objects.filter(query)
            .order_by()
            .only("id", "path_name", "media_kind", "is_live", "online", "tracks")
        )
        streams = {stream.path_name: stream for stream in existing_records}

        missing = [name for name in observed_names if name not in streams]
        if missing:
            Stream.objects.bulk_create(
                [
                    Stream(
                        path_name=name,
                        media_kind=kinds[name],
                        is_live=observation.paths[name].available,
                        online=observation.paths[name].online,
                        tracks=serialized_tracks[name],
                        last_seen_at=(
                            observation.observed_at if observation.paths[name].available else None
                        ),
                    )
                    for name in missing
                ],
                ignore_conflicts=True,
            )
            streams.update(
                Stream.objects.order_by()
                .only("id", "path_name", "media_kind", "is_live", "online", "tracks")
                .in_bulk(missing, field_name="path_name")
            )

        changed_streams: list[Stream] = []
        changed_fields: set[str] = set()
        for name, stream in streams.items():
            path = observation.paths.get(name)
            if path is None:
                # Previously live channel is now absent or hidden; clear its live state.
                if stream.is_live or stream.online is not False or stream.tracks:
                    stream.is_live = False
                    stream.online = False
                    stream.tracks = []
                    changed_streams.append(stream)
                    changed_fields.update({"is_live", "online", "tracks"})
                continue

            new_kind = kinds[name]
            new_is_live = path.available
            new_online = path.online
            new_tracks = serialized_tracks[name]
            row_changed = False

            if new_kind != Stream.MediaKind.UNKNOWN and stream.media_kind != new_kind:
                stream.media_kind = new_kind
                changed_fields.add("media_kind")
                row_changed = True
            if stream.is_live != new_is_live:
                stream.is_live = new_is_live
                changed_fields.add("is_live")
                row_changed = True
            if stream.online != new_online:
                stream.online = new_online
                changed_fields.add("online")
                row_changed = True
            if stream.tracks != new_tracks:
                stream.tracks = new_tracks
                changed_fields.add("tracks")
                row_changed = True
            if row_changed:
                changed_streams.append(stream)

            if new_is_live and effective_media_kind(stream.media_kind, path) != "audio":
                live_targets.append(CaptureTarget(stream_id=str(stream.pk), path_name=name))

        if changed_streams:
            Stream.objects.bulk_update(changed_streams, sorted(changed_fields))
        if live_names:
            Stream.objects.filter(path_name__in=live_names).update(
                last_seen_at=observation.observed_at
            )

        PollerStatus.record_success(
            started_at=started_at or observation.observed_at,
            observed_at=observation.observed_at,
        )

    live_targets.sort(key=lambda item: item.stream_id)
    return live_targets


def reconcile_media_server(
    *,
    client_factory: Callable[[], MediaMTXClient] = MediaMTXClient,
    now: Callable[[], datetime] = utc_now,
    clock: Callable[[], float] = time.monotonic,
) -> ReconcileOutcome:
    """
    Poll MediaMTX within `MEDIAMTX_RECONCILE_BUDGET_SECONDS`, commit changes atomically to
    PostgreSQL, and publish the live video target list for the isolated capture worker.
    """
    with reconcile_lock() as acquired:
        if not acquired:
            return "locked"
        started_at = now()
        try:
            deadline = clock() + settings.MEDIAMTX_RECONCILE_BUDGET_SECONDS
            with client_factory() as client:
                active_paths = client.list_active_paths(deadline=deadline)
                configured_paths = client.list_configured_paths(deadline=deadline)
            observation = observe(active_paths, configured_paths, now())
            live_targets = record_observation(observation, started_at=started_at)
        except Exception as error:
            reason = failure_reason(error)
            PollerStatus.record_failure(reason, now())
            logger.warning(
                "mediamtx_reconcile_failed reason=%s exception=%s message=%s",
                reason,
                type(error).__name__,
                error,
                exc_info=reason == "unknown",
            )
            return "failed"

        try:
            write_capture_targets(live_targets)
        except OSError as error:
            logger.warning("capture_targets_write_failed error=%s", error)

        logger.info(
            "mediamtx_reconcile_success path_count=%d live_video_targets=%d duration_seconds=%.3f",
            len(observation.paths),
            len(live_targets),
            (now() - started_at).total_seconds(),
        )
        return "refreshed"
