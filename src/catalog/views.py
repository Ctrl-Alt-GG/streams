from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.cache import get_conditional_response, patch_cache_control
from django.utils.http import quote_etag
from django.views.decorators.http import require_safe

from catalog.guides import get_publishing_configuration
from catalog.models import Stream
from catalog.services.catalog import CatalogService, StreamProjection
from catalog.services.thumbnails import (
    audio_thumbnail_url,
    fallback_thumbnail_url,
    get_thumbnail,
    get_thumbnail_etag,
)


def _home_context() -> dict:
    catalog = CatalogService().list(public_urls=False)
    live_streams: list[StreamProjection] = []
    inactive_streams: list[StreamProjection] = []
    for stream in catalog.streams:
        if stream.status == "live":
            live_streams.append(stream)
        else:
            inactive_streams.append(stream)

    # Only show a spotlight hero for a live channel (pinned featured channel, or first live
    # channel when multiple are live), and never duplicate the spotlighted channel in the grid.
    spotlight: StreamProjection | None = None
    featured_live = next((s for s in live_streams if s.is_featured), None)
    if featured_live is not None:
        spotlight = featured_live
    elif len(live_streams) > 1:
        spotlight = live_streams[0]

    grid_live_streams = (
        [s for s in live_streams if s.id != spotlight.id] if spotlight is not None else live_streams
    )

    return {
        "catalog": catalog,
        "source": catalog.source,
        "spotlight": spotlight,
        "live_streams": live_streams,
        "grid_live_streams": grid_live_streams,
        "inactive_streams": inactive_streams,
    }


@require_safe
def home(request):
    return render(request, "catalog/home.html", _home_context())


@require_safe
def home_fragment(request):
    response = render(request, "catalog/partials.html#home_catalog", _home_context())
    patch_cache_control(response, no_store=True)
    return response


@require_safe
def stream_detail(request, stream_id):
    service = CatalogService()
    try:
        source, stream = service.get(stream_id, public_urls=False)
    except Stream.DoesNotExist as error:
        raise Http404 from error
    other_live = service.list_other_live(stream_id, public_urls=False)
    return render(
        request,
        "catalog/stream_detail.html",
        {
            "source": source,
            "stream": stream,
            "other_live_streams": other_live,
        },
    )


@require_safe
def stream_meta_fragment(request, stream_id):
    """
    HTMX polling fragment for a channel page. Updates title, status badges, description, and the
    "Other live channels" rail via Idiomorph OOB swaps without disturbing the active player.
    Triggers `HX-Refresh: true` only if the channel disappeared or a fresh poll confirms a
    status/media-kind transition requiring the player to mount or unmount.
    """
    service = CatalogService()
    try:
        source, stream = service.get(stream_id, public_urls=False)
    except Stream.DoesNotExist:
        response = HttpResponse(status=204)
        response.headers["HX-Refresh"] = "true"
        patch_cache_control(response, no_store=True)
        return response

    initial_status = request.GET.get("status", "")
    initial_audio = request.GET.get("audio", "")
    current_audio = "1" if stream.audio_only else "0"
    if (
        source.status == "fresh"
        and initial_status
        and (stream.status != initial_status or (initial_audio and initial_audio != current_audio))
    ):
        response = HttpResponse(status=204)
        response.headers["HX-Refresh"] = "true"
        patch_cache_control(response, no_store=True)
        return response

    other_live = service.list_other_live(stream_id, public_urls=False)
    response = render(
        request,
        "catalog/partials.html#stream_detail_oob",
        {
            "source": source,
            "stream": stream,
            "other_live_streams": other_live,
        },
    )
    patch_cache_control(response, no_store=True)
    return response


@require_safe
def stream_thumbnail(request, stream_id):
    etag = get_thumbnail_etag(stream_id)
    max_age = min(30, settings.STREAM_THUMBNAIL_REFRESH_SECONDS)
    if etag is not None:
        quoted = quote_etag(etag)
        not_modified = get_conditional_response(request, etag=quoted)
        if not_modified is not None:
            not_modified.headers["ETag"] = quoted
            patch_cache_control(not_modified, public=True, max_age=max_age)
            return not_modified

        thumbnail = get_thumbnail(stream_id)
        if thumbnail is not None:
            response = HttpResponse(thumbnail.content, content_type=thumbnail.content_type)
            response.headers["ETag"] = quote_etag(thumbnail.etag)
            response.headers["X-Content-Type-Options"] = "nosniff"
            patch_cache_control(response, public=True, max_age=max_age)
            return response

    stream = Stream.objects.filter(pk=stream_id).only("path_name", "media_kind").first()
    if stream is None:
        raise Http404
    thumbnail_url = (
        audio_thumbnail_url(stream.path_name, public=False)
        if stream.media_kind == Stream.MediaKind.AUDIO
        else fallback_thumbnail_url(stream.path_name, public=False)
    )
    response = redirect(thumbnail_url)
    patch_cache_control(response, public=True, max_age=5)
    return response


@require_safe
def tutorial(request):
    return render(
        request,
        "catalog/tutorial.html",
        {"publishing": get_publishing_configuration()},
    )
