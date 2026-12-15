"""
Filesystem-backed WebP thumbnail storage and hardened PyAV HLS frame capture.

The isolated `capture` worker writes raw `.webp` files into `STREAM_THUMBNAIL_DIR` (a bounded
tmpfs volume in Compose, mounted read-only into `web`) and reads the live video list from
`STREAM_CAPTURE_TARGETS_FILE` (mounted read-only from `poller`). Web serves raw bytes directly
and computes ETags from file metadata so `304 Not Modified` responses never read the image file.
"""

import functools
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import Literal
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage

from catalog.services.media import effective_media_kind
from catalog.services.observations import Observation

logger = logging.getLogger(__name__)

THUMBNAIL_SIZE = (640, 360)
THUMBNAIL_ASSET_MANIFEST = "catalog/thumbnails/manifest.json"
THUMBNAIL_CONTENT_TYPE = "image/webp"
MAX_THUMBNAIL_BYTES = 1_048_576
MAX_DECODE_PIXELS = 8_294_400

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

ThumbnailKind = Literal["frame", "fallback", "offline", "audio"]


@dataclass(frozen=True, slots=True)
class CachedThumbnail:
    content: bytes
    content_type: str
    etag: str
    generated_at: datetime


@dataclass(frozen=True, slots=True)
class CaptureTarget:
    stream_id: str
    path_name: str


@dataclass(frozen=True, slots=True)
class ThumbnailAssetManifest:
    fallbacks: tuple[str, ...]
    audio_fallbacks: tuple[str, ...]
    offline: str


def thumbnail_dir() -> Path:
    return Path(settings.STREAM_THUMBNAIL_DIR)


def capture_targets_file() -> Path:
    return Path(settings.STREAM_CAPTURE_TARGETS_FILE)


def _thumbnail_path(stream_id: object) -> Path | None:
    stem = str(stream_id)
    if not _SAFE_ID_RE.fullmatch(stem):
        return None
    # Resolve the trusted directory only. Replace and unlink must act on the leaf itself.
    root = os.path.realpath(thumbnail_dir())
    candidate = os.path.normpath(os.path.join(root, f"{stem}.webp"))
    if not candidate.startswith(os.path.join(root, "")):
        return None
    return Path(candidate)


def _is_fresh_thumbnail(stat: os.stat_result) -> bool:
    return (
        S_ISREG(stat.st_mode)
        and 0 < stat.st_size <= MAX_THUMBNAIL_BYTES
        and time.time() - stat.st_mtime <= settings.STREAM_THUMBNAIL_CACHE_SECONDS
    )


def _stat_fresh_thumbnail(stream_id: object) -> os.stat_result | None:
    path = _thumbnail_path(stream_id)
    if path is None:
        return None
    try:
        stat = path.lstat()
    except OSError:
        return None
    return stat if _is_fresh_thumbnail(stat) else None


def _etag_from_stat(stat: os.stat_result) -> str:
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


def get_thumbnail_etag(stream_id: object) -> str | None:
    """Return a strong ETag for a fresh thumbnail without reading bytes."""
    stat = _stat_fresh_thumbnail(stream_id)
    return _etag_from_stat(stat) if stat is not None else None


def get_thumbnail_mtime(stream_id: object) -> datetime | None:
    stat = _stat_fresh_thumbnail(stream_id)
    return datetime.fromtimestamp(stat.st_mtime, tz=UTC) if stat is not None else None


def _open_thumbnail(path: str, flags: int) -> int:
    # The capture worker can replace a frame between the ETag check and open.
    # Reject symlinks at open time and avoid blocking on a FIFO before fstat.
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def get_thumbnail(stream_id: object) -> CachedThumbnail | None:
    path = _thumbnail_path(stream_id)
    if path is None:
        return None
    try:
        with open(path, "rb", opener=_open_thumbnail) as handle:
            stat = os.fstat(handle.fileno())
            if not _is_fresh_thumbnail(stat):
                return None
            content = handle.read(stat.st_size + 1)
    except OSError:
        return None
    if len(content) != stat.st_size:
        return None
    return CachedThumbnail(
        content=content,
        content_type=THUMBNAIL_CONTENT_TYPE,
        etag=_etag_from_stat(stat),
        generated_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
    )


def write_thumbnail(
    stream_id: object,
    content: bytes,
    *,
    generated_at: datetime | None = None,
) -> CachedThumbnail:
    if not content or len(content) > MAX_THUMBNAIL_BYTES:
        raise ValueError("Thumbnail payload is empty or exceeds size limit.")
    path = _thumbnail_path(stream_id)
    if path is None:
        raise ValueError("Invalid stream identifier for thumbnail path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".thumb-", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            if generated_at is not None:
                ts = generated_at.timestamp()
                os.utime(fd, (ts, ts))
            stat = os.fstat(fd)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return CachedThumbnail(
        content=content,
        content_type=THUMBNAIL_CONTENT_TYPE,
        etag=_etag_from_stat(stat),
        generated_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
    )


def delete_thumbnails(stream_ids: Iterable[object]) -> None:
    for stream_id in stream_ids:
        path = _thumbnail_path(stream_id)
        if path is not None:
            # Web mounts the thumbnail volume read-only; capture prunes stale files.
            with suppress(OSError):
                path.unlink(missing_ok=True)


def thumbnail_needs_refresh(stream_id: object, *, now: datetime | None = None) -> bool:
    generated_at = get_thumbnail_mtime(stream_id)
    if generated_at is None:
        return True
    current = now or datetime.now(UTC)
    return (current - generated_at).total_seconds() >= settings.STREAM_THUMBNAIL_REFRESH_SECONDS


def prune_thumbnails(active_ids: set[str] | None = None) -> int:
    """Remove expired thumbnails and thumbnails for streams no longer in active live targets."""
    root = thumbnail_dir()
    if not root.exists():
        return 0
    now_ts = time.time()
    max_age = settings.STREAM_THUMBNAIL_CACHE_SECONDS
    removed = 0
    for entry in root.iterdir():
        if entry.suffix != ".webp":
            continue
        try:
            stat = entry.lstat()
        except OSError:
            continue
        if not S_ISREG(stat.st_mode):
            continue
        expired = (now_ts - stat.st_mtime) > max_age
        if expired or (active_ids is not None and entry.stem not in active_ids):
            try:
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def write_capture_targets(targets: Iterable[CaptureTarget]) -> None:
    """Atomically publish the live video stream list read by the isolated capture worker."""
    target_path = capture_targets_file()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(UTC).isoformat(),
        "streams": [{"id": target.stream_id, "path_name": target.path_name} for target in targets],
    }
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".targets-", suffix=".tmp", dir=target_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
        os.replace(tmp_path, target_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def read_capture_targets() -> tuple[CaptureTarget, ...] | None:
    """
    Read the live video list written by `poller`. Returns `None` if missing, unreadable,
    or older than `MEDIAMTX_SNAPSHOT_RETENTION_SECONDS`.
    """
    target_path = capture_targets_file()
    try:
        raw = json.loads(target_path.read_bytes())
    except OSError, ValueError:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("streams"), list):
        return None
    updated_at_raw = raw.get("updated_at")
    if isinstance(updated_at_raw, str):
        try:
            updated_at = datetime.fromisoformat(updated_at_raw)
        except ValueError:
            return None
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - updated_at).total_seconds()
        if age > settings.MEDIAMTX_SNAPSHOT_RETENTION_SECONDS:
            return None
    targets: list[CaptureTarget] = []
    for item in raw["streams"]:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and isinstance(item.get("path_name"), str)
            and _SAFE_ID_RE.fullmatch(item["id"])
        ):
            targets.append(CaptureTarget(stream_id=item["id"], path_name=item["path_name"]))
    return tuple(targets)


def desired_thumbnail_kind(
    observation: Observation | None, path_name: str, media_kind: str
) -> ThumbnailKind:
    path = observation.path(path_name) if observation is not None else None
    if effective_media_kind(media_kind, path) == "audio":
        return "audio"
    if path is None:
        return "fallback"
    return "frame" if path.available else "offline"


def build_av_capture_options() -> dict[str, str]:
    """Build hardened FFmpeg/PyAV demuxer and decoder options passed into `av.open()`."""
    timeout = settings.STREAM_THUMBNAIL_CAPTURE_TIMEOUT_SECONDS
    options = {
        "rw_timeout": str(round(timeout * 1_000_000)),
        "protocol_whitelist": "http,https,tcp,tls",
        "tls_verify": "1" if settings.MEDIAMTX_HLS_VERIFY_TLS else "0",
        "max_pixels": str(MAX_DECODE_PIXELS),
        "threads": "1",
        "probesize": "1048576",
        "analyzeduration": "2000000",
    }
    if settings.MEDIAMTX_HLS_CA_BUNDLE:
        options["ca_file"] = settings.MEDIAMTX_HLS_CA_BUNDLE
    return options


def capture_thumbnail(hls_url: str) -> bytes:
    parsed = urlsplit(hls_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("HLS capture URL must use http or https.")

    import av
    from PIL import Image, ImageOps

    timeout = settings.STREAM_THUMBNAIL_CAPTURE_TIMEOUT_SECONDS
    options = build_av_capture_options()
    with av.open(hls_url, options=options, timeout=(timeout, timeout)) as container:
        if not container.streams.video:
            raise ValueError("The stream does not contain a video track.")
        video_stream = container.streams.video[0]
        video_stream.codec_context.thread_count = 1
        video_stream.codec_context.options = {"max_pixels": str(MAX_DECODE_PIXELS)}
        for frame in container.decode(video_stream):
            if frame.width * frame.height > MAX_DECODE_PIXELS:
                raise ValueError("Video frame exceeds the thumbnail decoder pixel limit.")
            image = ImageOps.pad(
                frame.to_image().convert("RGB"),
                THUMBNAIL_SIZE,
                method=Image.Resampling.LANCZOS,
            )
            output = BytesIO()
            image.save(output, format="WEBP", quality=82, method=4)
            return output.getvalue()
    raise ValueError("The stream ended before a video frame was decoded.")


# Artwork is addressed relative to the site on catalog HTML pages (matching CSP img-src 'self').
# API responses (`public=True`) emit absolute URLs under PUBLIC_BASE_URL for external consumers.


def fallback_thumbnail_url(seed: str, *, public: bool = True) -> str:
    manifest = _thumbnail_assets()
    return _thumbnail_variant_url(seed, manifest.fallbacks, public=public)


def audio_thumbnail_url(seed: str, *, public: bool = True) -> str:
    manifest = _thumbnail_assets()
    return _thumbnail_variant_url(seed, manifest.audio_fallbacks, public=public)


def _thumbnail_variant_url(
    seed: str,
    assets: tuple[str, ...],
    *,
    public: bool,
) -> str:
    digest = sha256(seed.encode()).digest()
    asset_index = digest[0] % len(assets)
    return _static_asset_url(assets[asset_index], public=public)


def offline_thumbnail_url(*, public: bool = True) -> str:
    manifest = _thumbnail_assets()
    return _static_asset_url(manifest.offline, public=public)


@functools.lru_cache(maxsize=1)
def _thumbnail_assets() -> ThumbnailAssetManifest:
    asset_path = finders.find(THUMBNAIL_ASSET_MANIFEST)
    if not isinstance(asset_path, str):
        raise FileNotFoundError(f"Static thumbnail asset not found: {THUMBNAIL_ASSET_MANIFEST}")
    try:
        manifest = json.loads(Path(asset_path).read_bytes())
    except json.JSONDecodeError as error:
        raise ValueError("Thumbnail asset manifest is not valid JSON.") from error
    return _parse_thumbnail_asset_manifest(manifest)


def _parse_thumbnail_asset_manifest(manifest: object) -> ThumbnailAssetManifest:
    if not isinstance(manifest, dict):
        raise ValueError("Thumbnail asset manifest must be an object.")

    fallback_names = _manifest_string_list(manifest, "fallbacks")
    audio_fallback_names = _manifest_string_list(manifest, "audio_fallbacks")
    offline = _manifest_string(manifest.get("offline"), "offline")
    return ThumbnailAssetManifest(
        fallbacks=fallback_names,
        audio_fallbacks=audio_fallback_names,
        offline=offline,
    )


def _manifest_string_list(manifest: dict, field: str) -> tuple[str, ...]:
    values = manifest.get(field)
    if not isinstance(values, list) or not values:
        raise ValueError(f"Thumbnail asset manifest {field} must be a non-empty array.")
    return tuple(_manifest_string(value, f"{field}[{index}]") for index, value in enumerate(values))


def _manifest_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Thumbnail asset manifest field '{field}' must be a non-empty string.")
    return value


def _static_asset_url(asset_name: str, *, public: bool) -> str:
    asset_url = staticfiles_storage.url(asset_name)
    if not public:
        return asset_url
    if asset_url.startswith("/") and not asset_url.startswith("//"):
        asset_url = asset_url.lstrip("/")
    return urljoin(f"{settings.PUBLIC_BASE_URL.rstrip('/')}/", asset_url)
