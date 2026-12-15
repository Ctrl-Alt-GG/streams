import uuid
from collections.abc import Iterable
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _


def get_stream_display_name(path_name: str, display_name: str = "") -> str:
    friendly_path_name = path_name.removeprefix("live/")
    return display_name or friendly_path_name or path_name


class BlockedPath(models.Model):
    path_name = models.CharField(max_length=512, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("path_name",)
        verbose_name = _("Hidden path")
        verbose_name_plural = _("Hidden paths")

    def __str__(self) -> str:
        return self.path_name

    def clean(self) -> None:
        super().clean()
        self.path_name = self.path_name.strip()
        if not self.path_name:
            raise ValidationError({"path_name": _("A blocked path name cannot be empty.")})


class Stream(models.Model):
    """
    A channel of the catalog. Its fields have two disjoint writers: organizers update the
    editorial fields (`save_overlay`), while the media server poller creates channels and
    updates the observed live fields (`catalog.services.reconciliation`).
    """

    EDITORIAL_FIELDS = frozenset({"display_name", "description", "is_featured"})

    class MediaKind(models.TextChoices):
        UNKNOWN = "unknown", _("Unknown")
        AUDIO = "audio", _("Audio")
        VIDEO = "video", _("Video")

    id = models.UUIDField(primary_key=True, default=uuid.uuid7, editable=False)
    path_name = models.CharField(max_length=512, unique=True, editable=False)
    display_name = models.CharField(max_length=200, blank=True)
    media_kind = models.CharField(
        max_length=7,
        choices=MediaKind,
        default=MediaKind.UNKNOWN,
        editable=False,
    )
    description = models.TextField(
        blank=True,
        help_text=_("Markdown is supported."),
        verbose_name=_("Description"),
    )
    is_featured = models.BooleanField(
        default=False,
        verbose_name=_("Featured"),
        help_text=_("Spotlight this channel on the homepage while it is live."),
    )
    is_live = models.BooleanField(default=False, editable=False)
    online = models.BooleanField(null=True, blank=True, editable=False)
    tracks = models.JSONField(default=list, blank=True, editable=False)
    # When the media server last had the path live. Channels offline past the retention window
    # leave the homepage list while keeping their direct URL.
    last_seen_at = models.DateTimeField(
        null=True, blank=True, editable=False, verbose_name=_("Last seen live")
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("path_name",)

    def __str__(self) -> str:
        return self.effective_name

    def save(self, *args, **kwargs) -> None:
        self.full_clean()
        super().save(*args, **kwargs)

    def save_overlay(self, fields: Iterable[str]) -> None:
        """
        Save only the editorial fields changed by an organizer so concurrent poller updates and
        edits to other fields remain intact.
        """
        changed = sorted(set(fields))
        if unexpected := set(changed) - self.EDITORIAL_FIELDS:
            raise ValueError(f"Not editorial fields: {', '.join(sorted(unexpected))}")
        if changed:
            self.save(update_fields=[*changed, "updated_at"])

    @property
    def effective_name(self) -> str:
        return get_stream_display_name(self.path_name, self.display_name)

    def clean(self) -> None:
        super().clean()
        self.display_name = self.display_name.strip()
        self.description = self.description.strip()
        if not self._state.adding:
            original = (
                type(self).objects.filter(pk=self.pk).values_list("path_name", flat=True).first()
            )
            if original is not None and original != self.path_name:
                raise ValidationError({"path_name": _("Stream path names are immutable.")})


class PollerStatus(models.Model):
    """Singleton row tracking the last successful MediaMTX poll and consecutive failures."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    observed_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
    failure_reason = models.CharField(max_length=32, blank=True, default="")

    class Meta:
        verbose_name = _("Poller status")
        verbose_name_plural = _("Poller status")

    def __str__(self) -> str:
        return f"PollerStatus(observed_at={self.observed_at}, failures={self.consecutive_failures})"

    @classmethod
    def load(cls) -> PollerStatus | None:
        return cls.objects.filter(pk=1).first()

    @classmethod
    def record_success(cls, started_at: datetime, observed_at: datetime) -> PollerStatus:
        status, _ = cls.objects.update_or_create(
            pk=1,
            defaults={
                "observed_at": observed_at,
                "last_attempt_at": started_at,
                "last_success_at": observed_at,
                "last_error_at": None,
                "consecutive_failures": 0,
                "failure_reason": "",
            },
        )
        return status

    @classmethod
    def record_failure(cls, reason: str, at: datetime) -> PollerStatus:
        with transaction.atomic():
            status = cls.objects.select_for_update().filter(pk=1).first()
            if status is None:
                return cls.objects.create(
                    pk=1,
                    last_attempt_at=at,
                    last_error_at=at,
                    consecutive_failures=1,
                    failure_reason=reason,
                )
            status.last_attempt_at = at
            status.last_error_at = at
            status.consecutive_failures += 1
            status.failure_reason = reason
            status.save(
                update_fields=[
                    "last_attempt_at",
                    "last_error_at",
                    "consecutive_failures",
                    "failure_reason",
                ]
            )
            return status
