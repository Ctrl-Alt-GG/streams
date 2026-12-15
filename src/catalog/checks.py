"""
System checks for catalog settings: endpoint URLs, positive durations, retention, and
trusted proxy network syntax.
"""

import ipaddress
from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, register

_ADDRESSES = {
    "PUBLIC_BASE_URL": {"http", "https"},
    "MEDIAMTX_API_BASE_URL": {"http", "https"},
    "MEDIAMTX_HLS_PUBLIC_BASE_URL": {"http", "https"},
    "MEDIAMTX_HLS_CAPTURE_BASE_URL": {"http", "https"},
    "MEDIAMTX_RTMP_PUBLIC_BASE_URL": {"rtmp", "rtmps"},
}
_POSITIVE = (
    "MEDIAMTX_API_CONNECT_TIMEOUT",
    "MEDIAMTX_API_READ_TIMEOUT",
    "MEDIAMTX_RECONCILE_INTERVAL_SECONDS",
    "MEDIAMTX_RECONCILE_BUDGET_SECONDS",
    "MEDIAMTX_FRESHNESS_SECONDS",
    "MEDIAMTX_SNAPSHOT_RETENTION_SECONDS",
    "STREAM_THUMBNAIL_CAPTURE_TIMEOUT_SECONDS",
    "STREAM_THUMBNAIL_REFRESH_SECONDS",
    "STREAM_THUMBNAIL_CACHE_SECONDS",
    "STREAM_THUMBNAIL_SCAN_SECONDS",
    "STREAM_THUMBNAIL_CAPTURES_PER_SCAN",
)
_ORDER = (
    (
        "MEDIAMTX_RECONCILE_INTERVAL_SECONDS",
        "MEDIAMTX_FRESHNESS_SECONDS",
        "Every check would count as stale before the next one.",
    ),
    (
        "MEDIAMTX_FRESHNESS_SECONDS",
        "MEDIAMTX_SNAPSHOT_RETENTION_SECONDS",
        "A check would expire before it counted as stale.",
    ),
)


@register()
def check_streams_settings(app_configs=None, **kwargs) -> list[Error]:
    errors = []
    for name, schemes in _ADDRESSES.items():
        parts = urlsplit(str(getattr(settings, name)))
        if parts.scheme not in schemes or not parts.hostname:
            errors.append(
                Error(
                    f"{name} has to be an absolute address with {' or '.join(sorted(schemes))}.",
                    id="streams.E001",
                )
            )
    for name in _POSITIVE:
        if not getattr(settings, name) > 0:
            errors.append(Error(f"{name} has to be greater than zero.", id="streams.E002"))
    if settings.STREAM_HIDE_OFFLINE_AFTER_DAYS < 0:
        errors.append(
            Error(
                "STREAM_HIDE_OFFLINE_AFTER_DAYS can't be negative. 0 keeps every channel.",
                id="streams.E003",
            )
        )
    for shorter, longer, why in _ORDER:
        if not getattr(settings, shorter) < getattr(settings, longer):
            errors.append(
                Error(f"{shorter} has to be less than {longer}.", hint=why, id="streams.E004")
            )
    if settings.STREAM_THUMBNAIL_CACHE_SECONDS < settings.STREAM_THUMBNAIL_REFRESH_SECONDS:
        errors.append(
            Error(
                "STREAM_THUMBNAIL_CACHE_SECONDS can't be less than "
                "STREAM_THUMBNAIL_REFRESH_SECONDS.",
                hint="Thumbnails would expire before they are refreshed.",
                id="streams.E004",
            )
        )
    for entry in settings.TRUSTED_PROXIES:
        try:
            ipaddress.ip_network(entry.strip(), strict=False)
        except ValueError:
            errors.append(
                Error(
                    f"TRUSTED_PROXIES entry {entry!r} is not a valid IP address or CIDR network.",
                    id="streams.E005",
                )
            )
    return errors
