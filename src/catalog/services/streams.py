"""On-demand stream cleanup verified directly against MediaMTX."""

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet

from catalog.models import Stream
from catalog.services.mediamtx import MediaMTXClient
from catalog.services.reconciliation import SETTINGS_PATHS
from catalog.services.thumbnails import delete_thumbnails

logger = logging.getLogger(__name__)

DeletionRefusal = Literal["unconfirmed"]


@dataclass(frozen=True, slots=True)
class DeletionGroups:
    """
    Streams sorted against a live MediaMTX query:
    - `absent`: no longer present on MediaMTX (deleted)
    - `published`: still active or configured on MediaMTX (kept)
    """

    absent: tuple[Stream, ...]
    published: tuple[Stream, ...]


def delete_absent_streams(
    stream_ids: Iterable[Any],
    *,
    before_delete: Callable[[QuerySet[Stream]], object] | None = None,
    client_factory: Callable[[], MediaMTXClient] | None = None,
) -> DeletionGroups | DeletionRefusal:
    """
    Query MediaMTX directly and delete only the selected streams whose paths MediaMTX no longer
    reports as active or configured. Calling MediaMTX on demand removes the need for multi-key
    Redis consensus or rolling-upgrade reverse-proxy locks.
    """
    ids = list(stream_ids)
    factory = client_factory or MediaMTXClient
    try:
        deadline = time.monotonic() + settings.MEDIAMTX_RECONCILE_BUDGET_SECONDS
        with factory() as client:
            active_paths = client.list_active_paths(deadline=deadline)
            configured_paths = client.list_configured_paths(deadline=deadline)
    except Exception as error:
        logger.warning(
            "mediamtx_delete_verify_failed exception=%s message=%s",
            type(error).__name__,
            error,
        )
        return "unconfirmed"

    present_paths = {path.name for path in active_paths}
    present_paths.update(
        path.name
        for path in configured_paths
        if not path.name.startswith("~") and path.name not in SETTINGS_PATHS
    )

    with transaction.atomic():
        streams = list(Stream.objects.select_for_update().filter(pk__in=ids))
        absent: list[Stream] = []
        published: list[Stream] = []
        for stream in streams:
            if stream.path_name in present_paths:
                published.append(stream)
            else:
                absent.append(stream)
        if absent:
            deleted = Stream.objects.filter(pk__in=[stream.pk for stream in absent])
            if before_delete is not None:
                before_delete(deleted)
            deleted.delete()

    if absent:
        delete_thumbnails([stream.pk for stream in absent])

    return DeletionGroups(absent=tuple(absent), published=tuple(published))
