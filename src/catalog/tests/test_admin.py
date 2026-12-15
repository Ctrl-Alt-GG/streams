from unittest.mock import patch

import httpx
from django.contrib import admin
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from catalog.admin import StreamAdmin
from catalog.models import BlockedPath, Stream
from catalog.services.catalog import CatalogService
from catalog.services.mediamtx import ConfiguredPath
from catalog.services.streams import delete_absent_streams
from catalog.tests.support import FakeMediaServer, MediaServerMixin, live_video


@override_settings(LANGUAGE_CODE="en")
class StreamAdminTests(MediaServerMixin, TestCase):
    changelist = "admin:catalog_stream_changelist"

    def run_action(self, action, streams):
        return self.client.post(
            reverse(self.changelist),
            {"action": action, "_selected_action": [str(stream.pk) for stream in streams]},
            follow=True,
        )

    def test_list_shows_hidden_streams_as_hidden(self):
        live = Stream.objects.create(path_name="live/main")
        hidden = Stream.objects.create(path_name="live/hidden")
        BlockedPath.objects.create(path_name=hidden.path_name)
        self.reconcile([live.path_name, hidden.path_name])
        self.client.force_login(self.organizer())
        response = self.client.get(reverse(self.changelist))
        statuses = {
            stream.path_name: stream.catalog_status for stream in response.context["cl"].result_list
        }
        self.assertEqual(statuses, {"live/main": "live", "live/hidden": "hidden"})
        self.assertContains(response, '<td class="field-status">Hidden</td>', html=True)
        self.assertContains(response, '<td class="field-status">Live</td>', html=True)

    def test_list_reads_statuses_without_projecting_the_catalog(self):
        Stream.objects.create(path_name="live/main")
        self.reconcile(["live/main"])
        self.client.force_login(self.organizer())
        with patch.object(CatalogService, "_project", side_effect=AssertionError("projected")):
            response = self.client.get(reverse(self.changelist))
        self.assertContains(response, '<td class="field-status">Live</td>', html=True)

    def test_hide_streams_uses_single_bulk_insert_without_n_plus_one(self):
        streams = [Stream.objects.create(path_name=f"live/ch-{i}") for i in range(10)]
        owner = self.organizer()
        self.client.force_login(owner)
        model_admin = StreamAdmin(Stream, admin.site)
        request = RequestFactory().post("/admin/")
        request.user = owner
        with (
            patch.object(model_admin, "message_user"),
            self.assertNumQueries(2),
        ):
            model_admin.hide_streams(request, Stream.objects.filter(pk__in=[s.pk for s in streams]))
        self.assertEqual(
            BlockedPath.objects.filter(path_name__in=[s.path_name for s in streams]).count(), 10
        )

    def test_deleting_a_stream_queries_mediamtx_directly_on_demand(self):
        present = Stream.objects.create(path_name="live/present")
        absent = Stream.objects.create(path_name="live/absent")
        configured = Stream.objects.create(path_name="live/configured")

        failing = FakeMediaServer(error=httpx.ConnectError("down"))
        self.assertEqual(
            delete_absent_streams([present.pk, absent.pk], client_factory=lambda: failing),
            "unconfirmed",
        )
        self.assertEqual(Stream.objects.count(), 3)

        server = FakeMediaServer(
            active=[live_video(present.path_name)],
            configured=[ConfiguredPath(name=configured.path_name)],
        )
        groups = delete_absent_streams(
            [present.pk, absent.pk, configured.pk], client_factory=lambda: server
        )
        self.assertEqual(groups.absent, (absent,))
        self.assertCountEqual(groups.published, (present, configured))
        self.assertEqual(
            sorted(Stream.objects.values_list("path_name", flat=True)),
            ["live/configured", "live/present"],
        )

    def test_bulk_delete_action_logs_deletions_and_reports_kept_channels(self):
        present = Stream.objects.create(path_name="live/present")
        absent = Stream.objects.create(path_name="live/absent")
        self.client.force_login(self.organizer())

        failing = FakeMediaServer(error=httpx.ConnectError("unreachable"))
        with patch("catalog.services.streams.MediaMTXClient", return_value=failing):
            response = self.run_action("delete_absent_streams", [present, absent])
        self.assertEqual(Stream.objects.count(), 2)
        self.assertContains(response, "Nothing was deleted")

        server = FakeMediaServer(active=[live_video(present.path_name)])
        with patch("catalog.services.streams.MediaMTXClient", return_value=server):
            response = self.run_action("delete_absent_streams", [present, absent])
        self.assertEqual(list(Stream.objects.values_list("path_name", flat=True)), ["live/present"])
        self.assertEqual(
            [str(message) for message in response.context["messages"]],
            [
                "Deleted 1 stream.",
                "Kept, as the media server still has them: present",
            ],
        )
        self.assertTrue(
            LogEntry.objects.filter(action_flag=DELETION, object_id=str(absent.pk)).exists()
        )

    def test_a_stream_is_deleted_from_the_list_only(self):
        stream = Stream.objects.create(path_name="live/absent")
        model_admin = StreamAdmin(Stream, admin.site)
        request = RequestFactory().get("/admin/")
        request.user = self.organizer()
        self.assertTrue(model_admin.has_delete_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request, stream))

    def test_actions_are_offered_by_permission(self):
        user = get_user_model().objects.create_user("staff", password="password", is_staff=True)
        user.user_permissions.add(
            *Permission.objects.filter(codename__in=["view_stream", "change_stream"])
        )
        self.client.force_login(user)

        def offered():
            form = self.client.get(reverse(self.changelist)).context["action_form"]
            return set() if form is None else {name for name, _ in form.fields["action"].choices}

        self.assertEqual(offered(), set())
        user.user_permissions.add(
            *Permission.objects.filter(codename__in=["add_blockedpath", "delete_blockedpath"])
        )
        self.assertEqual(offered(), {"", "hide_streams", "unhide_streams"})
        user.user_permissions.add(Permission.objects.get(codename="delete_stream"))
        self.assertEqual(offered(), {"", "hide_streams", "unhide_streams", "delete_absent_streams"})

    def test_unhide_shows_hidden_streams_again(self):
        stream = Stream.objects.create(path_name="live/hidden")
        BlockedPath.objects.create(path_name=stream.path_name)
        self.client.force_login(self.organizer())
        response = self.run_action("unhide_streams", [stream])
        self.assertFalse(BlockedPath.objects.filter(path_name=stream.path_name).exists())
        self.assertContains(response, "Selected streams are no longer hidden.")
        self.assertEqual(CatalogService().get(stream.id)[1].path_name, stream.path_name)

    def test_hidden_live_stream_is_not_deleted_while_mediamtx_still_has_it(self):
        stream = Stream.objects.create(
            path_name="live/secret", display_name="Main stage", description="Final at 18:00"
        )
        self.client.force_login(self.organizer())
        self.run_action("hide_streams", [stream])
        self.reconcile([stream.path_name])
        for url in (reverse("catalog:home"), reverse("catalog-api:stream-list")):
            self.assertNotContains(self.client.get(url), stream.path_name)

        present_server = FakeMediaServer(active=[live_video(stream.path_name)])
        with patch("catalog.services.streams.MediaMTXClient", return_value=present_server):
            response = self.run_action("delete_absent_streams", [stream])
        self.assertContains(response, "the media server still has them")
        stream.refresh_from_db()
        self.assertEqual(
            (stream.display_name, stream.description), ("Main stage", "Final at 18:00")
        )

        empty_server = FakeMediaServer()
        with patch("catalog.services.streams.MediaMTXClient", return_value=empty_server):
            self.run_action("delete_absent_streams", [stream])
        self.assertFalse(Stream.objects.exists())
