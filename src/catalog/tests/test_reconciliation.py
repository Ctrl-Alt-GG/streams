from unittest.mock import patch

import httpx
from django.db import DatabaseError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import PollerStatus, Stream
from catalog.services.catalog import CatalogService
from catalog.services.locks import reconcile_lock
from catalog.services.mediamtx import ActivePath, ConfiguredPath, MediaMTXClient
from catalog.services.observations import poller_source_state
from catalog.services.reconciliation import reconcile_media_server
from catalog.services.thumbnails import read_capture_targets
from catalog.tests.support import FakeMediaServer, MediaServerMixin, live_video


class ReconciliationTests(MediaServerMixin, TestCase):
    def test_reconnect_preserves_stream_id_and_offline_page(self):
        self.reconcile(["live/stable"])
        first = Stream.objects.get(path_name="live/stable")
        self.reconcile([])
        source, offline = CatalogService().get(first.id)
        self.assertEqual(source.status, "fresh")
        self.assertEqual(offline.status, "offline")
        self.assertEqual(
            self.client.get(reverse("catalog:stream-detail", args=[first.id])).status_code, 200
        )
        self.reconcile(["live/stable"])
        self.assertEqual(Stream.objects.get(path_name="live/stable").id, first.id)

    def test_bad_names_do_not_stop_a_healthy_stream(self):
        self.reconcile(["live/..", "a" * 513, "live/good"])
        self.assertEqual(list(Stream.objects.values_list("path_name", flat=True)), ["live/good"])
        self.assertEqual(CatalogService().list().streams[0].status, "live")

    def test_a_failed_check_keeps_the_last_complete_one(self):
        self.reconcile(["live/main"])
        first_observed = PollerStatus.load().observed_at
        server = FakeMediaServer([], error=httpx.ConnectError("refused"))
        with self.assertLogs("catalog.services.reconciliation", level="WARNING"):
            outcome = reconcile_media_server(client_factory=lambda: server)
        self.assertEqual(outcome, "failed")
        status_row = PollerStatus.load()
        self.assertEqual(status_row.observed_at, first_observed)
        self.assertEqual(poller_source_state().status, "stale")
        self.assertEqual(status_row.failure_reason, "transport")
        self.assertEqual(status_row.consecutive_failures, 1)
        self.assertTrue(Stream.objects.get(path_name="live/main").is_live)

        self.reconcile(["live/main"])
        self.assertEqual(poller_source_state().status, "fresh")
        self.assertEqual(PollerStatus.load().consecutive_failures, 0)

    def test_a_check_whose_database_writes_fail_leaves_no_success_timestamp(self):
        server = FakeMediaServer([live_video("live/main")])
        with (
            patch(
                "catalog.services.reconciliation.record_observation",
                side_effect=DatabaseError("connection lost"),
            ),
            self.assertLogs("catalog.services.reconciliation", level="WARNING"),
        ):
            outcome = reconcile_media_server(client_factory=lambda: server)
        self.assertEqual(outcome, "failed")
        self.assertEqual(poller_source_state().status, "unavailable")
        self.assertEqual(PollerStatus.load().failure_reason, "unknown")

    def test_a_check_while_another_is_under_way_does_nothing(self):
        server = FakeMediaServer([live_video("live/main")])
        with reconcile_lock() as acquired:
            self.assertTrue(acquired)
            self.assertEqual(reconcile_media_server(client_factory=lambda: server), "locked")
        self.assertFalse(Stream.objects.exists())

    def test_a_stream_deleted_meanwhile_is_created_again_without_failing_the_check(self):
        self.reconcile(["live/main"])
        Stream.objects.all().delete()
        self.reconcile(["live/main"])
        self.assertTrue(Stream.objects.filter(path_name="live/main").exists())

    def test_settings_paths_and_patterns_of_the_configuration_are_not_channels(self):
        server = FakeMediaServer(
            configured=[
                ConfiguredPath(name=name) for name in ["all", "all_others", "~^live/.*$", "rec"]
            ]
        )
        self.reconcile([], server)
        self.assertEqual(list(Stream.objects.values_list("path_name", flat=True)), ["rec"])

    def test_incomplete_listing_fails_without_recording_channels(self):
        for endpoint in ("/v3/paths/list", "/v3/config/paths/list"):
            with self.subTest(endpoint=endpoint):
                self.reconcile(["live/original"])
                first_observed = PollerStatus.load().observed_at

                def answer(request, endpoint=endpoint):
                    return httpx.Response(
                        200,
                        json={
                            "itemCount": 2 if request.url.path == endpoint else 1,
                            "pageCount": 1,
                            "items": [{"name": "live/other", "available": True}],
                        },
                    )

                with httpx.Client(
                    base_url="https://media.example/", transport=httpx.MockTransport(answer)
                ) as client:
                    result = reconcile_media_server(client_factory=lambda: MediaMTXClient(client))
                self.assertEqual(result, "failed")
                self.assertEqual(PollerStatus.load().failure_reason, "schema")
                self.assertEqual(poller_source_state().status, "stale")
                self.assertEqual(PollerStatus.load().observed_at, first_observed)
                self.assertFalse(Stream.objects.filter(path_name="live/other").exists())

    def test_unrelated_server_details_cannot_hide_healthy_tracks_and_writes_capture_targets(self):
        def answer(request):
            items = (
                []
                if "/config/" in request.url.path
                else [
                    {
                        "name": "live/main",
                        "available": True,
                        "readers": "unused",
                        "source": True,
                        "inboundBytes": -1,
                        "outboundBytes": "bad",
                        "tracks2": [
                            1,
                            {"codec": "H264", "codecProps": {"width": 1280, "height": -1}},
                            {"codec": "Opus"},
                        ],
                    }
                ]
            )
            return httpx.Response(
                200, json={"items": items, "pageCount": len(items), "itemCount": len(items)}
            )

        with httpx.Client(
            base_url="https://media.example/", transport=httpx.MockTransport(answer)
        ) as client:
            self.assertEqual(
                reconcile_media_server(client_factory=lambda: MediaMTXClient(client)), "refreshed"
            )
        result = self.client.get("/api/v1/streams/").json()["results"][0]
        self.assertEqual(result["status"], "live")
        self.assertEqual([track["codec"] for track in result["tracks"]], ["H264", "Opus"])
        self.assertIsNone(result["tracks"][0]["height"])
        targets = read_capture_targets()
        self.assertEqual([t.path_name for t in targets], ["live/main"])

    def test_unchanged_check_only_advances_live_timestamps_and_poller_status(self):
        server = FakeMediaServer([live_video("live/main")], [ConfiguredPath(name="live/off")])
        self.reconcile([], server)
        first = Stream.objects.get(path_name="live/main").last_seen_at
        with CaptureQueriesContext(connection) as calls:
            self.reconcile([], server)
        statements = [query["sql"] for query in calls]
        self.assertFalse(any(q.startswith("INSERT") and "catalog_stream" in q for q in statements))
        stream_writes = [q for q in statements if q.startswith("UPDATE") and "catalog_stream" in q]
        self.assertEqual(len(stream_writes), 1)
        self.assertNotIn("media_kind", stream_writes[0])
        stream = Stream.objects.get(path_name="live/main")
        self.assertGreater(stream.last_seen_at, first)
        self.assertEqual(stream.last_seen_at, PollerStatus.load().observed_at)
        self.assertIsNone(Stream.objects.get(path_name="live/off").last_seen_at)

    def test_unknown_media_keeps_the_last_known_kind(self):
        self.reconcile(["live/main"])
        stream = Stream.objects.get()
        for tracks, kind in [
            ([], "video"),
            ([{"codec": "Opus"}], "audio"),
            ([{"codec": "?"}], "audio"),
        ]:
            server = FakeMediaServer(
                [ActivePath(name=stream.path_name, available=True, tracks2=tracks)]
            )
            self.reconcile([], server)
            stream.refresh_from_db()
            self.assertEqual(stream.media_kind, kind)
