"""Django Ninja API endpoints and Pydantic schemas for the stream directory."""

from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import HttpRequest
from django.utils.translation import gettext as _
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError
from ninja.security import SessionAuth
from pydantic import ConfigDict, Field, model_validator

from catalog.guides import get_publishing_configuration
from catalog.models import Stream
from catalog.services.catalog import CatalogService


class TrackSchema(Schema):
    codec: str
    width: int | None = None
    height: int | None = None
    sample_rate: int | None = None
    channel_count: int | None = None


class StreamSchema(Schema):
    id: UUID
    display_name: str
    description: str
    effective_name: str
    status: Literal["live", "offline", "unknown"]
    available: bool | None
    online: bool | None
    audio_only: bool
    tracks: list[TrackSchema]
    observed_at: str | None
    stale: bool
    watch_url: str
    thumbnail_url: str
    hls_url: str | None


class SourceSchema(Schema):
    status: Literal["fresh", "stale", "unavailable"]
    observed_at: str | None
    age_seconds: float | None
    failure_count: int = Field(ge=0)


class StreamListEnvelopeSchema(Schema):
    source: SourceSchema
    results: list[StreamSchema]


class StreamDetailEnvelopeSchema(Schema):
    source: SourceSchema
    result: StreamSchema


class StreamOverlayIn(Schema):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=200)
    description: str | None = None

    @model_validator(mode="after")
    def _require_non_empty_valid_fields(self) -> StreamOverlayIn:
        if not self.model_fields_set:
            raise ValueError(_("Provide at least one overlay field."))
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(_("Overlay fields cannot be null."))
        return self


class StreamOverlaySchema(Schema):
    display_name: str
    description: str


class PublishingConfigurationSchema(Schema):
    server_url: str
    authentication_required: bool
    stream_key_prefix: str
    stream_key_example: str
    ffmpeg_template: str


def apply_stream_overlay(stream: Stream, payload: StreamOverlayIn) -> Stream:
    """Apply validated editorial overlay fields to a Stream without touching poller fields."""
    fields = sorted(payload.model_fields_set)
    for field in fields:
        setattr(stream, field, getattr(payload, field))
    stream.save_overlay(fields)
    return stream


class StaffStreamEditAuth(SessionAuth):
    """Require an active Django staff session with `catalog.change_stream` permission."""

    def authenticate(self, request: HttpRequest, key: str | None) -> Any:
        user = request.user
        if not user.is_authenticated:
            return None
        if not (user.is_active and user.is_staff and user.has_perm("catalog.change_stream")):
            raise HttpError(403, "You do not have permission to edit streams.")
        return user


api = NinjaAPI(
    title="Streams API",
    version="1.0.0",
    description="Read-only stream listing with staff-managed display names.",
    urls_namespace="catalog-api",
    docs_url=None,
    openapi_url=None,
)


@api.exception_handler(NinjaValidationError)
def _handle_ninja_validation_error(request: HttpRequest, exc: NinjaValidationError):
    return api.create_response(request, {"detail": exc.errors}, status=400)


@api.exception_handler(DjangoValidationError)
def _handle_django_validation_error(request: HttpRequest, exc: DjangoValidationError):
    detail = exc.message_dict if hasattr(exc, "message_dict") else exc.messages
    return api.create_response(request, {"detail": detail}, status=400)


@api.exception_handler(Stream.DoesNotExist)
def _handle_stream_not_found(request: HttpRequest, exc: Stream.DoesNotExist):
    return api.create_response(request, {"detail": "Not found."}, status=404)


@api.get(
    "/streams/",
    response=StreamListEnvelopeSchema,
    operation_id="stream_list",
    url_name="stream-list",
)
def stream_list(request: HttpRequest):
    catalog = CatalogService().list()
    return {"source": catalog.source, "results": list(catalog.streams)}


@api.get(
    "/streams/{uuid:stream_id}/",
    response=StreamDetailEnvelopeSchema,
    operation_id="stream_retrieve",
    url_name="stream-detail",
)
def stream_detail(request: HttpRequest, stream_id: UUID):
    source, stream = CatalogService().get(stream_id)
    return {"source": source, "result": stream}


@api.patch(
    "/streams/{uuid:stream_id}/",
    response=StreamOverlaySchema,
    auth=StaffStreamEditAuth(),
    operation_id="stream_update_overlay",
    url_name="stream-update",
)
def stream_update_overlay(request: HttpRequest, stream_id: UUID, payload: StreamOverlayIn):
    stream = Stream.objects.get(pk=stream_id)
    return apply_stream_overlay(stream, payload)


@api.get(
    "/tutorial/",
    response=PublishingConfigurationSchema,
    operation_id="publishing_configuration_retrieve",
    url_name="tutorial",
)
def publishing_configuration(request: HttpRequest):
    return get_publishing_configuration()
