from unittest.mock import patch

import httpx
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import Stream
from catalog.services.cache import reconcile_lock
from catalog.services.catalog import CatalogService
from catalog.services.mediamtx import ActivePath, ConfiguredPath, MediaMTXClient
from catalog.services.observations import observation_state, read_health, read_observation
from catalog.services.reconciliation import reconcile_media_server
from catalog.services.streams import delete_absent_streams
from catalog.services.thumbnails import desired_thumbnail_kind
from catalog.tests.support import FakeMediaServer, MediaServerMixin, live_video


class ReconciliationTests(MediaServerMixin, TestCase):
    def setUp(self):
        cache.clear()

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
        complete = read_observation()
        server = FakeMediaServer([], error=httpx.ConnectError("refused"))
        with self.assertLogs("catalog.services.reconciliation", level="WARNING"):
            outcome = reconcile_media_server(client_factory=lambda: server)
        self.assertEqual(outcome, "failed")
        self.assertEqual(read_observation(), complete)
        self.assertEqual(observation_state().status, "stale")
        self.assertEqual(read_health().reason, "transport")
        self.assertEqual(read_health().consecutive_failures, 1)
        self.reconcile(["live/main"])
        self.assertEqual(observation_state().status, "fresh")
        self.assertEqual(read_health().consecutive_failures, 0)

    def test_a_check_whose_database_writes_fail_publishes_nothing(self):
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
        self.assertIsNone(read_observation())
        self.assertEqual(read_health().reason, "unknown")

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

    def test_incomplete_listing_never_publishes_or_confirms_absence(self):
        stream = Stream.objects.create(path_name="live/absent")
        for endpoint in ("/v3/paths/list", "/v3/config/paths/list"):
            with self.subTest(endpoint=endpoint):
                self.reconcile(["live/original"])
                complete = read_observation()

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
                self.assertEqual(read_health().reason, "schema")
                self.assertEqual(observation_state().status, "stale")
                self.assertEqual(read_observation(), complete)
                self.assertEqual(delete_absent_streams([stream.pk]), "unconfirmed")
                self.assertFalse(Stream.objects.filter(path_name="live/other").exists())

    def test_complete_listings_may_overlap_and_configured_channels_stay(self):
        configured = ConfiguredPath(name="live/backup")
        self.reconcile(
            [],
            FakeMediaServer(
                [live_video("live/main")], [configured, ConfiguredPath(name="live/main")]
            ),
        )
        self.assertEqual(
            len(delete_absent_streams(Stream.objects.values_list("pk", flat=True)).published), 2
        )

    def test_unrelated_server_details_cannot_hide_healthy_tracks(self):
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
        self.assertEqual(
            desired_thumbnail_kind(read_observation(), "live/main", "unknown"), "frame"
        )

    def test_unchanged_check_only_advances_live_timestamps(self):
        server = FakeMediaServer([live_video("live/main")], [ConfiguredPath(name="live/off")])
        self.reconcile([], server)
        first = Stream.objects.get(path_name="live/main").last_seen_at
        with CaptureQueriesContext(connection) as calls:
            self.reconcile([], server)
        statements = [query["sql"] for query in calls]
        self.assertFalse(any(q.startswith("INSERT") for q in statements))
        writes = [q for q in statements if q.startswith("UPDATE")]
        self.assertEqual(len(writes), 1)
        self.assertNotIn("media_kind", writes[0])
        self.assertEqual(
            sum(q.startswith("SELECT") and "catalog_stream" in q for q in statements), 1
        )
        stream = Stream.objects.get(path_name="live/main")
        self.assertGreater(stream.last_seen_at, first)
        self.assertEqual(stream.last_seen_at, read_observation().observed_at)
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
