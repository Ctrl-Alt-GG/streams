from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from catalog.models import BlockedPath, Stream
from catalog.services import streams as stream_commands
from catalog.services.catalog import CatalogService

STATUS_LABELS = {
    "live": _("Live"),
    "offline": _("Offline"),
    "unknown": _("Unknown"),
    "hidden": _("Hidden"),
}


class StreamChangeList(ChangeList):
    def get_results(self, request) -> None:
        super().get_results(request)
        streams = list(self.result_list)
        statuses = CatalogService().statuses(streams)
        hidden = set(
            BlockedPath.objects.filter(
                path_name__in=[stream.path_name for stream in streams]
            ).values_list("path_name", flat=True)
        )
        for stream in streams:
            stream.catalog_status = "hidden" if stream.path_name in hidden else statuses[stream.pk]


@admin.register(BlockedPath)
class BlockedPathAdmin(admin.ModelAdmin):
    list_display = ("path_name", "created_at")
    search_fields = ("path_name",)
    readonly_fields = ("created_at",)
    fields = ("path_name", "created_at")


@admin.register(Stream)
class StreamAdmin(admin.ModelAdmin):
    actions = ("hide_streams", "unhide_streams", "delete_absent_streams")
    list_display = (
        "effective_name",
        "path_name",
        "status",
        "is_featured",
        "last_seen_at",
        "updated_at",
    )
    list_filter = ("is_featured",)
    search_fields = ("path_name", "display_name", "description")
    readonly_fields = ("id", "path_name", "last_seen_at", "created_at", "updated_at")
    fields = (
        "id",
        "path_name",
        "display_name",
        "description",
        "is_featured",
        "last_seen_at",
        "created_at",
        "updated_at",
    )

    @admin.action(description=_("Hide selected streams from the catalog"), permissions=["hide"])
    def hide_streams(self, request, queryset):
        paths = queryset.values_list("path_name", flat=True)
        BlockedPath.objects.bulk_create(
            [BlockedPath(path_name=path_name) for path_name in paths],
            ignore_conflicts=True,
        )
        self.message_user(request, _("Selected streams are hidden. Playback remains accessible."))

    @admin.action(description=_("Unhide selected streams"), permissions=["unhide"])
    def unhide_streams(self, request, queryset):
        BlockedPath.objects.filter(path_name__in=queryset.values("path_name")).delete()
        self.message_user(request, _("Selected streams are no longer hidden."))

    @admin.action(
        description=_("Delete selected streams that the media server no longer has"),
        permissions=["delete"],
    )
    def delete_absent_streams(self, request, queryset):
        groups = stream_commands.delete_absent_streams(
            queryset.values_list("pk", flat=True),
            before_delete=lambda deleted: self.log_deletions(request, deleted),
        )
        if groups == "unconfirmed":
            message = _(
                "Nothing was deleted, as the media server's streams can't be confirmed right now. "
                "Try again in a minute."
            )
            self.message_user(request, message, messages.ERROR)
            return
        if absent := groups.absent:
            message = ngettext(
                "Deleted %(count)d stream.", "Deleted %(count)d streams.", len(absent)
            )
            self.message_user(request, message % {"count": len(absent)}, messages.SUCCESS)
        if groups.published:
            message = _("Kept, as the media server still has them: %(names)s")
            self.message_user(request, message % _names(groups.published), messages.WARNING)

    def has_add_permission(self, request) -> bool:
        return False

    def has_hide_permission(self, request) -> bool:
        return self.has_change_permission(request) and request.user.has_perm(
            "catalog.add_blockedpath"
        )

    def has_unhide_permission(self, request) -> bool:
        return self.has_change_permission(request) and request.user.has_perm(
            "catalog.delete_blockedpath"
        )

    def has_delete_permission(self, request, obj=None) -> bool:
        # Streams are deleted with the list action only so each deletion is verified against
        # MediaMTX before removing its record.
        return obj is None and super().has_delete_permission(request)

    def save_model(self, request, obj, form, change) -> None:
        # Only the editorial fields: the poller updates live state concurrently.
        obj.save_overlay(form.changed_data)

    def get_actions(self, request, action_location=admin.ActionLocation.CHANGE_LIST):
        actions = super().get_actions(request, action_location)
        actions.pop("delete_selected", None)
        return actions

    def get_changelist(self, request, **kwargs):
        return StreamChangeList

    @admin.display(description=_("Status"))
    def status(self, obj) -> str:
        return STATUS_LABELS[obj.catalog_status]


def _names(streams: tuple[Stream, ...]) -> dict:
    return {"names": ", ".join(stream.effective_name for stream in streams)}
