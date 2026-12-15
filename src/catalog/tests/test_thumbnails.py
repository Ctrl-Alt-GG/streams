import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from stat import S_IMODE
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from catalog.management.commands.run_capture import run_capture_pass
from catalog.services import thumbnails
from catalog.services.playback import build_hls_capture_url
from catalog.services.thumbnails import (
    CaptureTarget,
    build_av_capture_options,
    capture_targets_file,
    capture_thumbnail,
    delete_thumbnails,
    get_thumbnail,
    get_thumbnail_etag,
    prune_thumbnails,
    read_capture_targets,
    thumbnail_dir,
    thumbnail_needs_refresh,
    write_capture_targets,
    write_thumbnail,
)


def clear_thumbnail_storage():
    root = thumbnail_dir()
    if root.exists():
        for entry in root.iterdir():
            if entry.is_file():
                entry.unlink(missing_ok=True)
    capture_targets_file().unlink(missing_ok=True)


class ThumbnailStorageAndCaptureTests(SimpleTestCase):
    def setUp(self):
        clear_thumbnail_storage()

    def tearDown(self):
        clear_thumbnail_storage()

    def test_etag_and_freshness_do_not_read_image_bytes(self):
        self.assertTrue(thumbnail_needs_refresh("stream-1"))
        self.assertIsNone(get_thumbnail_etag("stream-1"))
        written = write_thumbnail("stream-1", b"webp-bytes")
        self.assertEqual(get_thumbnail_etag("stream-1"), written.etag)
        self.assertFalse(thumbnail_needs_refresh("stream-1"))
        delete_thumbnails(["stream-1"])
        self.assertTrue(thumbnail_needs_refresh("stream-1"))
        self.assertIsNone(get_thumbnail("stream-1"))

    @override_settings(STREAM_THUMBNAIL_CACHE_SECONDS=180, STREAM_THUMBNAIL_REFRESH_SECONDS=60)
    def test_expired_thumbnails_become_unavailable_and_pruned(self):
        old_time = datetime.now(UTC) - timedelta(seconds=300)
        write_thumbnail("expired", b"old-frame", generated_at=old_time)
        write_thumbnail("fresh", b"new-frame")
        self.assertIsNone(get_thumbnail("expired"))
        self.assertIsNone(get_thumbnail_etag("expired"))
        self.assertEqual(get_thumbnail("fresh").content, b"new-frame")

        removed = prune_thumbnails(active_ids={"fresh"})
        self.assertEqual(removed, 1)
        self.assertFalse((thumbnail_dir() / "expired.webp").exists())
        self.assertTrue((thumbnail_dir() / "fresh.webp").exists())

    def test_invalid_stream_ids_cannot_traverse_directories(self):
        for stream_id in ("../escape", "/absolute", "sub/file", r"..\escape", "a" * 65):
            with self.subTest(stream_id=stream_id):
                with self.assertRaises(ValueError):
                    write_thumbnail(stream_id, b"frame")
                self.assertIsNone(get_thumbnail(stream_id))
                self.assertIsNone(get_thumbnail_etag(stream_id))

    def test_published_thumbnails_and_capture_targets_are_owner_only(self):
        write_thumbnail("stream-1", b"frame")
        write_capture_targets([CaptureTarget("stream-1", "live/demo")])
        for path in (thumbnail_dir() / "stream-1.webp", capture_targets_file()):
            with self.subTest(path=path):
                self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)

    def test_thumbnail_link_cannot_expose_or_overwrite_capture_targets(self):
        targets = (CaptureTarget("stream-1", "live/demo"),)
        write_capture_targets(targets)
        write_thumbnail("stream-1", b"frame")
        self.assertIsNotNone(get_thumbnail_etag("stream-1"))

        # A link can appear after the web view checks the ETag.
        path = thumbnail_dir() / "stream-1.webp"
        path.unlink()
        path.symlink_to(capture_targets_file())
        self.assertIsNone(get_thumbnail("stream-1"))
        self.assertIsNone(get_thumbnail_etag("stream-1"))
        self.assertTrue(thumbnail_needs_refresh("stream-1"))

        written = write_thumbnail("stream-1", b"new frame")
        self.assertEqual(get_thumbnail("stream-1"), written)
        self.assertEqual(read_capture_targets(), targets)

    def test_av_capture_options_enforce_tls_whitelist_and_decoder_limits(self):
        options = build_av_capture_options()
        self.assertEqual(options["protocol_whitelist"], "http,https,tcp,tls")
        self.assertEqual(options["tls_verify"], "1")
        self.assertEqual(options["max_pixels"], "8294400")
        self.assertEqual(options["threads"], "1")
        self.assertEqual(options["probesize"], "1048576")
        self.assertEqual(options["analyzeduration"], "2000000")

        with self.settings(MEDIAMTX_HLS_CA_BUNDLE="/etc/ssl/custom.pem"):
            self.assertEqual(build_av_capture_options()["ca_file"], "/etc/ssl/custom.pem")

        for bad_url in ("file:///etc/passwd", "ftp://media.example/index.m3u8", "/local/path"):
            with self.subTest(url=bad_url), self.assertRaises(ValueError):
                capture_thumbnail(bad_url)

    @override_settings(STREAM_THUMBNAIL_CAPTURES_PER_SCAN=2, STREAM_THUMBNAIL_REFRESH_SECONDS=60)
    def test_capture_pass_needs_no_database_and_rotates_fairly_on_failures(self):
        # SimpleTestCase rejects every database query, matching config.settings.capture.
        targets = [CaptureTarget(f"s-{i}", f"live/ch-{i}") for i in range(4)]
        write_capture_targets(targets)
        self.assertEqual(len(read_capture_targets()), 4)

        now = datetime.now(UTC)
        write_thumbnail("s-0", b"frame", generated_at=now - timedelta(seconds=90))
        write_thumbnail("s-3", b"frame", generated_at=now)
        attempts: dict[str, datetime] = {}
        called: list[str] = []

        def fake_capture(url: str) -> bytes:
            called.append(url)
            if url.endswith("/ch-1/index.m3u8"):
                raise ValueError("broken decoder")
            return b"captured-webp"

        with patch(
            "catalog.management.commands.run_capture.capture_thumbnail", side_effect=fake_capture
        ):
            count = run_capture_pass(attempts, now=now)
        # s-1 and s-2 had no thumbnails yet; s-1 failed, s-2 succeeded.
        self.assertEqual(count, 1)
        self.assertEqual(
            called,
            [build_hls_capture_url("live/ch-1"), build_hls_capture_url("live/ch-2")],
        )
        self.assertEqual(get_thumbnail("s-2").content, b"captured-webp")
        self.assertIsNone(get_thumbnail("s-1"))

        # Next pass rotates to s-0 (old frame) and s-1 (retried after s-0) rather than starving s-0.
        called.clear()
        with patch(
            "catalog.management.commands.run_capture.capture_thumbnail", side_effect=fake_capture
        ):
            count = run_capture_pass(attempts, now=now + timedelta(seconds=15))
        self.assertEqual(count, 1)
        self.assertEqual(
            called,
            [build_hls_capture_url("live/ch-0"), build_hls_capture_url("live/ch-1")],
        )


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
from catalog.models import BlockedPath, PollerStatus, Stream
from catalog.services.thumbnails import write_thumbnail

with connection.schema_editor() as editor:
    editor.create_model(Stream)
    editor.create_model(BlockedPath)
    editor.create_model(PollerStatus)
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
