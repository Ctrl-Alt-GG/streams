import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import LockNotOwnedError

from catalog.models import Stream
from catalog.services import thumbnails
from catalog.services.cache import read_public_cache, reconcile_lock
from catalog.services.observations import OBSERVATION_KEY, read_observation
from catalog.services.playback import build_hls_capture_url
from catalog.services.thumbnails import (
    delete_thumbnails,
    desired_thumbnail_kind,
    get_thumbnail,
    record_dispatch,
    thumbnail_lock,
    thumbnail_needs_refresh,
    write_thumbnail,
)
from catalog.tasks import refresh_stream_thumbnail, refresh_stream_thumbnails
from catalog.tests.support import MediaServerMixin, observe


def written_at(moment: datetime, stream_id, content=b"a frame"):
    with patch("catalog.services.thumbnails.datetime") as clock:
        clock.now.return_value = moment
        write_thumbnail(stream_id, content)


class ThumbnailCacheTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_freshness_reads_metadata_without_loading_image(self):
        with patch("catalog.services.thumbnails.get_thumbnail", side_effect=AssertionError):
            self.assertTrue(thumbnail_needs_refresh("stream"))
            write_thumbnail("stream", b"a frame")
            self.assertFalse(thumbnail_needs_refresh("stream"))
            delete_thumbnails(["stream"])
            self.assertTrue(thumbnail_needs_refresh("stream"))

    def test_expired_locks_do_not_fail_completed_work(self):
        for lock_context in [reconcile_lock, lambda: thumbnail_lock("id")]:
            with self.subTest(lock=lock_context), patch("catalog.services.cache.cache") as mocked:
                lock = MagicMock()
                lock.acquire.return_value = True
                lock.release.side_effect = LockNotOwnedError("expired")
                mocked.lock.return_value = lock
                with lock_context() as acquired:
                    self.assertTrue(acquired)

    def test_cache_outage_does_not_allow_worker_lock_bypass(self):
        for lock_context in [reconcile_lock, lambda: thumbnail_lock("id")]:
            with self.subTest(lock=lock_context), patch("catalog.services.cache.cache") as mocked:
                mocked.lock.return_value.acquire.side_effect = RedisConnectionError("down")
                with self.assertRaises(RedisConnectionError), lock_context():
                    self.fail("Lock acquisition must not succeed while Redis is down")

    def test_capture_needs_no_database(self):
        # SimpleTestCase fails any query, like the capture worker's settings.
        observe({"live/video": {"available": True, "tracks": [{"codec": "H264"}]}})
        with patch("catalog.tasks.capture_thumbnail", return_value=b"a frame") as capture:
            self.assertEqual(refresh_stream_thumbnail.run("id", "live/video", "video"), "captured")
        capture.assert_called_once_with(build_hls_capture_url("live/video"))
        self.assertEqual(get_thumbnail("id").content, b"a frame")

    def test_a_thumbnail_shows_a_frame_of_live_video_only(self):
        observation = observe(
            {
                "live/video": {"available": True, "tracks": [{"codec": "H264"}]},
                "live/radio": {"available": True, "tracks": [{"codec": "Opus"}]},
                "live/off": {"available": False},
            }
        )
        for path_name, media_kind, kind in [
            ("live/video", "unknown", "frame"),
            ("live/radio", "unknown", "audio"),
            ("live/off", "video", "offline"),
            ("live/off", "audio", "audio"),
            ("live/missing", "video", "fallback"),
        ]:
            with self.subTest(path_name=path_name, media_kind=media_kind):
                self.assertEqual(desired_thumbnail_kind(observation, path_name, media_kind), kind)
        self.assertEqual(desired_thumbnail_kind(None, "live/video", "audio"), "audio")
        self.assertEqual(desired_thumbnail_kind(None, "live/video", "video"), "fallback")

    def test_cache_errors_outside_transport_failures_are_not_hidden(self):
        with (
            patch("catalog.services.cache.cache.get", side_effect=ValueError("bad serializer")),
            self.assertRaises(ValueError),
        ):
            read_public_cache("key")

    def test_cache_read_warning_sanitizes_key_without_changing_cache_lookup(self):
        key = "cache\r\nkey"
        with (
            patch(
                "catalog.services.cache.cache.get",
                side_effect=RedisConnectionError("unavailable"),
            ) as cache_get,
            self.assertLogs("catalog.services.cache", level="WARNING") as logs,
        ):
            self.assertIsNone(read_public_cache(key))

        cache_get.assert_called_once_with(key)
        self.assertNotIn("\r", logs.output[0])
        self.assertNotIn("\n", logs.output[0])

    @override_settings(STREAM_THUMBNAIL_REFRESH_SECONDS=60)
    def test_old_thumbnail_is_refreshed(self):
        written_at(datetime.now(UTC) - timedelta(minutes=2), "old", b"old image")
        self.assertTrue(thumbnail_needs_refresh("old"))


class ThumbnailScanTests(MediaServerMixin, TestCase):
    def setUp(self):
        cache.clear()

    def test_thumbnail_scan_gives_the_capture_worker_the_stream_details(self):
        self.reconcile(["live/video"])
        stream = Stream.objects.get(path_name="live/video")
        with patch.object(refresh_stream_thumbnail, "apply_async") as apply_async:
            self.assertEqual(refresh_stream_thumbnails.run(), "queued:1")
        apply_async.assert_called_once_with(
            args=(str(stream.id), "live/video", "video"),
            expires=settings.STREAM_THUMBNAIL_TASK_EXPIRES_SECONDS,
        )

    @override_settings(STREAM_THUMBNAIL_CAPTURES_PER_SCAN=2, STREAM_THUMBNAIL_REFRESH_SECONDS=60)
    def test_a_scan_queues_the_oldest_thumbnails_first_and_no_more_than_get_captured(self):
        self.reconcile(["live/a", "live/b", "live/c", "live/d"])
        streams = {stream.path_name: stream for stream in Stream.objects.all()}
        now = datetime.now(UTC)
        written_at(now - timedelta(minutes=5), streams["live/a"].id)
        written_at(now - timedelta(minutes=2), streams["live/c"].id)
        written_at(now, streams["live/d"].id)
        with patch.object(refresh_stream_thumbnail, "apply_async") as apply_async:
            self.assertEqual(refresh_stream_thumbnails.run(), "queued:2")
        queued = [call.kwargs["args"][1] for call in apply_async.call_args_list]
        # live/b has no thumbnail yet; live/d's is current.
        self.assertEqual(queued, ["live/b", "live/a"])

    def queued(self):
        with patch.object(refresh_stream_thumbnail, "apply_async") as dispatch:
            refresh_stream_thumbnails.run()
        return [call.kwargs["args"] for call in dispatch.call_args_list]

    @override_settings(STREAM_THUMBNAIL_CAPTURES_PER_SCAN=3)
    def test_expired_tasks_and_decode_failures_cannot_starve_other_streams(self):
        names = [f"live/{i}" for i in range(6)]
        self.reconcile(names)
        first = self.queued()
        self.assertEqual(len(first), 3)
        with patch("catalog.tasks.capture_thumbnail", side_effect=ValueError("broken")):
            self.assertEqual(refresh_stream_thumbnail.run(*first[0]), "fallback")
        second = self.queued()
        self.assertCountEqual([row[1] for row in first + second], names)
        self.assertEqual(self.queued(), first)
        with patch("catalog.tasks.capture_thumbnail", return_value=b"frame"):
            self.assertEqual(refresh_stream_thumbnail.run(*first[0]), "captured")
        self.reconcile([*names, "live/new"])
        self.assertEqual(self.queued()[0][1], "live/new")
        self.assertNotIn(first[0], self.queued())

    @override_settings(STREAM_THUMBNAIL_CAPTURES_PER_SCAN=1)
    def test_rejected_dispatch_does_not_count_as_an_attempt(self):
        self.reconcile(["live/a", "live/b"])
        with (
            patch.object(refresh_stream_thumbnail, "apply_async", side_effect=OSError) as broker,
            self.assertRaises(OSError),
        ):
            refresh_stream_thumbnails.run()
        rejected = broker.call_args.kwargs["args"]
        self.assertEqual(self.queued(), [rejected])
        self.assertNotEqual(self.queued(), [rejected])

    def test_one_scan_batches_metadata_and_cleans_up_aged_records_without_loading_frames(self):
        names = [f"live/{i}" for i in range(12)]
        self.reconcile(names)
        old = datetime.now(UTC) - timedelta(days=30)
        offline = Stream.objects.bulk_create(
            [Stream(path_name=f"old/{i}", last_seen_at=old) for i in range(512)]
        )
        for stream in (offline[0], offline[-1]):
            write_thumbnail(stream.id, b"stale")
        with (
            patch.object(cache, "get", wraps=cache.get) as read,
            patch.object(cache, "delete_many", wraps=cache.delete_many) as deleted,
            patch.object(cache, "get_many", return_value={}) as fetched,
        ):
            self.assertEqual(len(self.queued()), 3)
        self.assertLessEqual(read.call_count, 1)
        self.assertGreater(fetched.call_count, 0)
        self.assertLessEqual(fetched.call_count, 3)
        keys = [key for call in fetched.call_args_list for key in call.args[0]]
        self.assertEqual(len(keys), 24)
        self.assertTrue(all(key.endswith((":generated-at", ":dispatched-at")) for key in keys))
        self.assertLessEqual(deleted.call_count, 3)
        for stream in (offline[0], offline[-1]):
            self.assertIsNone(get_thumbnail(stream.id))

    def test_global_priority_across_batches_and_metadata_expiry(self):
        names = [f"live/{i}" for i in range(300)]
        self.reconcile(names)
        expected = [
            str(pk) for pk in Stream.objects.order_by("pk").values_list("pk", flat=True)[:3]
        ]
        with patch.object(cache, "set", wraps=cache.set) as write:
            queued = self.queued()
        self.assertEqual([row[0] for row in queued], expected)
        self.assertEqual(write.call_count, 3)
        for call in write.call_args_list:
            self.assertGreater(call.kwargs["timeout"], 100 * settings.STREAM_THUMBNAIL_SCAN_SECONDS)

    def test_lost_snapshot_during_capture_preserves_last_good_frame(self):
        stream = Stream.objects.create(path_name="live/video")
        observe({stream.path_name: {"available": True}})
        written_at(datetime.now(UTC) - timedelta(minutes=5), stream.pk, b"good")

        def lost(_url):
            cache.delete(OBSERVATION_KEY)
            return b"unconfirmed"

        with patch("catalog.tasks.capture_thumbnail", side_effect=lost):
            self.assertEqual(
                refresh_stream_thumbnail.run(str(stream.pk), stream.path_name, "video"), "retained"
            )
        self.assertEqual(self.queued(), [])
        self.assertEqual(get_thumbnail(stream.pk).content, b"good")

    def test_capture_checks_eligibility_once_under_lock_and_after_decoding(self):
        for state, expected in (
            ({"available": False}, "offline"),
            ({"available": True, "tracks": [{"codec": "Opus"}]}, "audio"),
        ):
            with self.subTest(state=state):
                observe({"live/video": {"available": True}})

                def changed(_url, state=state):
                    observe({"live/video": state})
                    return b"invalid"

                with (
                    patch("catalog.tasks.capture_thumbnail", side_effect=changed),
                    patch("catalog.tasks.read_observation", wraps=read_observation) as read,
                ):
                    self.assertEqual(
                        refresh_stream_thumbnail.run("id", "live/video", "video"), expected
                    )
                self.assertEqual(read.call_count, 2)
                self.assertIsNone(get_thumbnail("id"))

    @override_settings(STREAM_THUMBNAIL_CAPTURES_PER_SCAN=1)
    def test_dispatch_age_cannot_make_a_frame_fresh_or_outrank_a_later_success(self):
        names = ["live/a", "live/b"]
        self.reconcile(names)
        streams = {s.path_name: str(s.pk) for s in Stream.objects.all()}
        now = datetime.now(UTC)
        record_dispatch(streams["live/a"], now - timedelta(minutes=5), 2)
        written_at(now - timedelta(minutes=2), streams["live/a"])
        written_at(now - timedelta(minutes=3), streams["live/b"])
        self.assertEqual(self.queued()[0][1], "live/b")
        self.assertEqual(self.queued()[0][1], "live/a")
        self.assertTrue(thumbnail_needs_refresh(streams["live/b"]))
        with patch("catalog.tasks.capture_thumbnail", side_effect=ValueError("broken")):
            outcome = refresh_stream_thumbnail.run(streams["live/b"], "live/b", "video")
        self.assertEqual(outcome, "retained")
        self.assertEqual(get_thumbnail(streams["live/b"]).content, b"a frame")


class ThumbnailAssetTests(SimpleTestCase):
    def tearDown(self):
        thumbnails._thumbnail_assets.cache_clear()

    def test_manifest_validation_and_path_stable_artwork(self):
        thumbnails._thumbnail_assets.cache_clear()
        with (
            patch.object(thumbnails.finders, "find", return_value=None),
            self.assertRaises(FileNotFoundError),
        ):
            thumbnails.fallback_thumbnail_url("live/main")
        for raw in (b"", b"bad", b"[]", b'{"fallbacks": []}'):
            with (
                self.subTest(raw=raw),
                patch.object(thumbnails.Path, "read_bytes", return_value=raw),
                self.assertRaises(ValueError),
            ):
                thumbnails.fallback_thumbnail_url("live/main")
        for artwork in (thumbnails.fallback_thumbnail_url, thumbnails.audio_thumbnail_url):
            first = artwork("live/main", public=False)
            self.assertTrue(first.startswith("/static/catalog/thumbnails/"))
            self.assertEqual(artwork("live/main", public=False), first)

    def test_web_routes_do_not_load_media_decoders(self):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
import django
import sys

django.setup()
from django.db import connection
from django.test import Client
from catalog.models import BlockedPath, Stream
from catalog.services.thumbnails import write_thumbnail

with connection.schema_editor() as editor:
    editor.create_model(Stream)
    editor.create_model(BlockedPath)
stream = Stream.objects.create(path_name="live/demo")
write_thumbnail(stream.pk, b"frame")
client = Client()
assert client.get("/").status_code == 200
assert client.get(f"/streams/{stream.pk}/thumbnail/").content == b"frame"
assert "av" not in sys.modules and "PIL.Image" not in sys.modules
""",
            ],
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "config.settings.test",
                "DJANGO_ALLOWED_HOSTS": "testserver",
                "PYTHONPATH": str(settings.BASE_DIR / "src"),
            },
            check=True,
        )
