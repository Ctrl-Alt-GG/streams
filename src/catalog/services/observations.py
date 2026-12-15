"""
Pydantic models for MediaMTX track metadata and poller freshness state.

Live channel states and the poller's latest health live in PostgreSQL (`Stream` and
`PollerStatus`), eliminating multi-key Redis consensus.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from django.conf import settings
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    OnErrorOmit,
    TypeAdapter,
    ValidationError,
    WrapValidator,
    model_validator,
)

from catalog.models import PollerStatus

SourceStatus = Literal["fresh", "stale", "unavailable"]
FailureReason = Literal["auth", "schema", "server", "timeout", "transport", "unknown"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _unknown_if_invalid(value: Any, handler) -> Any:
    # A property in an unusable form counts as unknown so one malformed track value
    # never drops the track or fails the whole poll.
    try:
        return handler(value)
    except ValidationError:
        return None


Dimension = Annotated[
    int | None, Field(strict=True, ge=1, le=65_535), WrapValidator(_unknown_if_invalid)
]
SampleRate = Annotated[
    int | None, Field(strict=True, ge=1, le=1_000_000), WrapValidator(_unknown_if_invalid)
]
ChannelCount = Annotated[
    int | None, Field(strict=True, ge=1, le=255), WrapValidator(_unknown_if_invalid)
]


class MediaTrack(BaseModel):
    """
    A single media track reported by MediaMTX (`tracks2`, with properties in `codecProps`)
    or stored in `Stream.tracks`.
    """

    model_config = ConfigDict(frozen=True)

    codec: str = "unknown"
    width: Dimension = None
    height: Dimension = None
    sample_rate: SampleRate = None
    channel_count: ChannelCount = None

    @model_validator(mode="before")
    @classmethod
    def _from_media_server(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        properties = data.get("codecProps")
        if not isinstance(properties, Mapping):
            properties = data
        return {
            "codec": str(data.get("codec") or data.get("type") or "unknown"),
            "width": properties.get("width"),
            "height": properties.get("height"),
            "sample_rate": properties.get("sample_rate", properties.get("sampleRate")),
            "channel_count": properties.get("channel_count", properties.get("channelCount")),
        }


# A track that is not an object is omitted while keeping the remaining tracks.
MediaTracks = list[OnErrorOmit[MediaTrack]]
_TRACKS_ADAPTER = TypeAdapter(MediaTracks)


def parse_tracks(raw_tracks: object) -> tuple[MediaTrack, ...]:
    if not isinstance(raw_tracks, list | tuple):
        return ()
    return tuple(_TRACKS_ADAPTER.validate_python(raw_tracks))


def serialize_tracks(tracks: tuple[MediaTrack, ...] | list[MediaTrack]) -> list[dict[str, Any]]:
    return [track.model_dump(mode="json") for track in tracks]


class PathObservation(BaseModel):
    model_config = ConfigDict(frozen=True)

    available: bool
    online: bool | None = None
    tracks: tuple[MediaTrack, ...] = ()


class Observation(BaseModel):
    """One complete MediaMTX poll snapshot ready to be persisted to PostgreSQL."""

    model_config = ConfigDict(frozen=True)

    observed_at: AwareDatetime
    paths: dict[str, PathObservation]

    def path(self, name: str) -> PathObservation | None:
        return self.paths.get(name)

    def is_live(self, name: str) -> bool:
        path = self.paths.get(name)
        return path is not None and path.available


@dataclass(frozen=True, slots=True)
class SourceState:
    """
    Whether the latest stored poll is fresh, stale, or unavailable (never polled or past
    the retention window).
    """

    status: SourceStatus
    observed_at: datetime | None
    age_seconds: float | None
    failure_count: int


def poller_source_state(
    status_row: PollerStatus | None = None, *, now: datetime | None = None
) -> SourceState:
    row = status_row if status_row is not None else PollerStatus.load()
    if row is None or row.observed_at is None:
        return SourceState(
            status="unavailable",
            observed_at=None,
            age_seconds=None,
            failure_count=row.consecutive_failures if row is not None else 0,
        )
    age = max(0.0, ((now or utc_now()) - row.observed_at).total_seconds())
    if age >= settings.MEDIAMTX_SNAPSHOT_RETENTION_SECONDS:
        return SourceState(
            status="unavailable",
            observed_at=None,
            age_seconds=None,
            failure_count=row.consecutive_failures,
        )
    failed_since = row.last_error_at is not None and (
        row.last_success_at is None or row.last_error_at > row.last_success_at
    )
    status: SourceStatus = (
        "stale" if age >= settings.MEDIAMTX_FRESHNESS_SECONDS or failed_since else "fresh"
    )
    return SourceState(
        status=status,
        observed_at=row.observed_at,
        age_seconds=round(age, 3),
        failure_count=row.consecutive_failures,
    )
