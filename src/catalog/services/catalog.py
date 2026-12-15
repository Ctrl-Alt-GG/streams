from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urljoin

from django.conf import settings
from django.db.models import Q, QuerySet
from django.urls import reverse

from catalog.models import BlockedPath, Stream
from catalog.services.media import effective_media_kind, format_track_badges
from catalog.services.observations import (
    MediaTrack,
    PathObservation,
    SourceState,
    SourceStatus,
    parse_tracks,
    poller_source_state,
    utc_now,
)
from catalog.services.playback import build_hls_url, is_safe_path
from catalog.services.thumbnails import (
    audio_thumbnail_url,
    fallback_thumbnail_url,
    get_thumbnail_etag,
    offline_thumbnail_url,
)

StreamStatus = Literal["live", "offline", "unknown"]


@dataclass(frozen=True, slots=True)
class StreamProjection:
    id: str
    path_name: str
    display_name: str
    description: str
    effective_name: str
    status: StreamStatus
    available: bool | None
    online: bool | None
    audio_only: bool
    is_featured: bool
    tracks: tuple[MediaTrack, ...]
    track_badges: tuple[str, ...]
    last_seen_at: datetime | None
    observed_at: str | None
    stale: bool
    watch_url: str
    thumbnail_url: str
    hls_url: str | None


@dataclass(frozen=True, slots=True)
class SourceProjection:
    status: SourceStatus
    observed_at: str | None
    age_seconds: float | None
    failure_count: int


@dataclass(frozen=True, slots=True)
class CatalogProjection:
    source: SourceProjection
    streams: tuple[StreamProjection, ...]


_PROJECTION_FIELDS = (
    "id",
    "path_name",
    "display_name",
    "description",
    "media_kind",
    "is_featured",
    "is_live",
    "online",
    "tracks",
    "last_seen_at",
)


def stream_status(record: Stream, source_status: SourceStatus) -> StreamStatus:
    if source_status == "unavailable":
        return "unknown"
    return "live" if record.is_live else "offline"


class CatalogService:
    """
    Projects channels stored in PostgreSQL into UI and API view models.
    """

    def __init__(
        self,
        *,
        read_state: Callable[[], SourceState] = poller_source_state,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._read_state = read_state
        self._now = now

    def list(self, *, public_urls: bool = True, include_unseen: bool = False) -> CatalogProjection:
        state = self._read_state()
        source = self._source(state)
        records = self._visible_records()
        if not include_unseen:
            records = self._recently_seen(records)
        streams = (
            self._project(record, source, public_urls=public_urls)
            for record in records.order_by().only(*_PROJECTION_FIELDS)
            if is_safe_path(record.path_name)
        )
        return CatalogProjection(source, tuple(sorted(streams, key=self._sort_key)))

    def list_other_live(
        self, exclude_stream_id: Any, *, public_urls: bool = False
    ) -> tuple[StreamProjection, ...]:
        state = self._read_state()
        if state.status == "unavailable":
            return ()
        source = self._source(state)
        records = (
            self._visible_records()
            .filter(is_live=True)
            .exclude(pk=exclude_stream_id)
            .order_by()
            .only(*_PROJECTION_FIELDS)
        )
        streams = (
            self._project(record, source, public_urls=public_urls)
            for record in records
            if is_safe_path(record.path_name)
        )
        return tuple(sorted(streams, key=self._sort_key))

    def statuses(self, records: Iterable[Stream]) -> dict[Any, StreamStatus]:
        state = self._read_state()
        return {record.pk: stream_status(record, state.status) for record in records}

    def get(
        self, stream_id, *, public_urls: bool = True
    ) -> tuple[SourceProjection, StreamProjection]:
        record = self._visible_records().only(*_PROJECTION_FIELDS).get(pk=stream_id)
        if not is_safe_path(record.path_name):
            raise Stream.DoesNotExist
        state = self._read_state()
        source = self._source(state)
        return source, self._project(record, source, public_urls=public_urls)

    @staticmethod
    def _visible_records() -> QuerySet[Stream]:
        blocked_paths = BlockedPath.objects.values_list("path_name", flat=True)
        return Stream.objects.exclude(path_name__in=blocked_paths)

    def _recently_seen(self, records: QuerySet[Stream]) -> QuerySet[Stream]:
        days = settings.STREAM_HIDE_OFFLINE_AFTER_DAYS
        if not days:
            return records
        cutoff = self._now() - timedelta(days=days)
        return records.filter(
            Q(last_seen_at__gte=cutoff)
            | Q(last_seen_at__isnull=True, created_at__gte=cutoff)
            | Q(is_live=True)
        )

    @staticmethod
    def _source(state: SourceState) -> SourceProjection:
        return SourceProjection(
            status=state.status,
            observed_at=state.observed_at.isoformat() if state.observed_at is not None else None,
            age_seconds=state.age_seconds,
            failure_count=state.failure_count,
        )

    def _project(
        self,
        record: Stream,
        source: SourceProjection,
        *,
        public_urls: bool,
    ) -> StreamProjection:
        status = stream_status(record, source.status)
        tracks = () if source.status == "unavailable" else parse_tracks(record.tracks)
        path_obs = (
            PathObservation(available=record.is_live, online=record.online, tracks=tracks)
            if source.status != "unavailable"
            else None
        )
        audio_only = effective_media_kind(record.media_kind, path_obs) == "audio"
        watch_path = reverse("catalog:stream-detail", kwargs={"stream_id": record.id})
        watch_url = self._catalog_url(watch_path, public=public_urls)

        if audio_only:
            thumbnail_url = audio_thumbnail_url(record.path_name, public=public_urls)
        elif status == "live":
            thumbnail_path = reverse("catalog:stream-thumbnail", kwargs={"stream_id": record.id})
            # Append the local file ETag on HTML pages so HTMX/Idiomorph refreshes live frames
            # in place as soon as the capture worker writes a newer WebP.
            if not public_urls and (etag := get_thumbnail_etag(record.id)):
                thumbnail_path = f"{thumbnail_path}?v={etag}"
            thumbnail_url = self._catalog_url(thumbnail_path, public=public_urls)
        elif status == "offline":
            thumbnail_url = offline_thumbnail_url(public=public_urls)
        else:
            thumbnail_url = fallback_thumbnail_url(record.path_name, public=public_urls)

        return StreamProjection(
            id=str(record.pk),
            path_name=record.path_name,
            display_name=record.display_name,
            description=record.description,
            effective_name=record.effective_name,
            status=status,
            available=None if source.status == "unavailable" else status == "live",
            online=None if source.status == "unavailable" else record.online,
            audio_only=audio_only,
            is_featured=record.is_featured,
            tracks=tracks,
            track_badges=format_track_badges(tracks),
            last_seen_at=record.last_seen_at,
            observed_at=source.observed_at,
            stale=source.status != "fresh",
            watch_url=watch_url,
            thumbnail_url=thumbnail_url,
            hls_url=build_hls_url(record.path_name) if status == "live" else None,
        )

    @staticmethod
    def _catalog_url(path: str, *, public: bool) -> str:
        if not public:
            return path
        return urljoin(f"{settings.PUBLIC_BASE_URL.rstrip('/')}/", path.lstrip("/"))

    @staticmethod
    def _sort_key(stream: StreamProjection) -> tuple:
        rank = {"live": 0, "offline": 1, "unknown": 2}
        return (
            rank[stream.status],
            0 if (stream.status == "live" and stream.is_featured) else 1,
            stream.effective_name.casefold(),
            stream.id,
        )
