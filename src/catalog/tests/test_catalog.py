from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from catalog.models import BlockedPath, PollerStatus, Stream
from catalog.services.catalog import CatalogService
from catalog.services.thumbnails import delete_thumbnails, write_thumbnail
from catalog.templatetags.catalog_markdown import render_markdown
from catalog.tests.support import FakeMediaServer, MediaServerMixin, live_video, observe


class CatalogTests(MediaServerMixin, TestCase):
    def tearDown(self):
        for stream_id in Stream.objects.values_list("id", flat=True):
            delete_thumbnails([stream_id])

    def test_legacy_bad_rows_do_not_break_catalog_or_api(self):
        Stream.objects.bulk_create([Stream(path_name="live/.."), Stream(path_name="live/good")])
        self.reconcile(["live/good"])
        self.assertEqual(self.client.get("/").status_code, 200)
        response = self.client.get("/api/v1/streams/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["results"]), 1)

    def test_one_channel_with_odd_track_properties_does_not_break_the_list(self):
        server = FakeMediaServer(
            [live_video("live/odd", width="broken", height=360), live_video("live/good")]
        )
        self.reconcile([], server)
        response = self.client.get("/api/v1/streams/")
        self.assertEqual(response.status_code, 200)
        odd = next(item for item in response.json()["results"] if item["effective_name"] == "odd")
        self.assertEqual(
            odd["tracks"],
            [
                {
                    "codec": "H264",
                    "width": None,
                    "height": 360,
                    "sample_rate": None,
                    "channel_count": None,
                },
            ],
        )

    def test_stream_insert_does_not_run_redundant_clean_select(self):
        unsaved = Stream(path_name="live/single-insert")
        with self.assertNumQueries(0):
            unsaved.clean()
        unsaved.save()
        unsaved.path_name = "live/mutated"
        with self.assertRaises(ValidationError):
            unsaved.clean()

    def test_detail_lookup_does_not_project_entire_catalog(self):
        good = Stream.objects.create(path_name="live/good")
        with patch.object(
            CatalogService, "list", side_effect=AssertionError("whole catalog loaded")
        ):
            self.assertEqual(CatalogService().get(good.id)[1].id, str(good.id))

    def test_hidden_stream_cannot_be_retrieved(self):
        stream = Stream.objects.create(path_name="live/hidden")
        BlockedPath.objects.create(path_name=stream.path_name)
        with self.assertRaises(Stream.DoesNotExist):
            CatalogService().get(stream.id)

    def test_detail_page_uses_htmx_meta_polling_and_bundled_vendor_scripts(self):
        stream = Stream.objects.create(path_name="live/radio", media_kind=Stream.MediaKind.AUDIO)
        observe({stream.path_name: {"available": True, "tracks": [{"codec": "Opus"}]}})
        response = self.client.get(reverse("catalog:stream-detail", args=[stream.id]))
        self.assertContains(response, "/static/catalog/vendor/js/hls.min.js")
        self.assertContains(response, "/static/catalog/vendor/js/htmx.min.js")
        self.assertContains(response, "/static/catalog/vendor/js/idiomorph-ext.min.js")
        self.assertContains(response, reverse("catalog:stream-meta-fragment", args=[stream.id]))
        self.assertNotContains(response, "https://streams.invalid/hls/live/radio/hls.min.js")

    def test_overlay_validation_errors_answer_400(self):
        user = self.organizer()
        self.client.force_login(user)
        stream = Stream.objects.create(path_name="live/test")
        with patch.object(
            Stream, "save", side_effect=ValidationError({"display_name": ["Invalid"]})
        ):
            response = self.client.patch(
                f"/api/v1/streams/{stream.id}/",
                {"display_name": "new"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 400)

    def test_staff_downgrade_revokes_existing_session_write_access(self):
        user = get_user_model().objects.create_user("staff", password="password", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="change_stream"))
        stream = Stream.objects.create(path_name="live/test")
        self.client.force_login(user)
        url = f"/api/v1/streams/{stream.id}/"
        response = self.client.patch(
            url, {"display_name": "before"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        get_user_model().objects.filter(pk=user.pk).update(is_staff=False)
        response = self.client.patch(
            url, {"display_name": "after"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)
        stream.refresh_from_db()
        self.assertEqual(stream.display_name, "before")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(user.user_permissions.filter(codename="change_stream").exists())

    def test_staff_status_without_model_permission_cannot_edit(self):
        user = get_user_model().objects.create_user("staff", password="password", is_staff=True)
        self.client.force_login(user)
        stream = Stream.objects.create(path_name="live/test")
        response = self.client.patch(
            f"/api/v1/streams/{stream.id}/",
            {"display_name": "new"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_anonymous_cannot_patch_stream_or_read_openapi_schema(self):
        stream = Stream.objects.create(path_name="live/test")
        response = self.client.patch(
            f"/api/v1/streams/{stream.id}/",
            {"display_name": "anon"},
            content_type="application/json",
        )
        self.assertIn(response.status_code, {401, 403})
        self.assertEqual(self.client.get("/api/schema/").status_code, 403)
        self.client.force_login(self.organizer())
        schema = self.client.get("/api/schema/")
        self.assertEqual(schema.status_code, 200)
        self.assertIn("/api/v1/streams/", schema.json()["paths"])

    def test_audio_identity_survives_missing_expired_and_restored_observations(self):
        stream = Stream.objects.create(path_name="live/radio", media_kind=Stream.MediaKind.AUDIO)
        source, projection = CatalogService().get(stream.id)
        self.assertEqual(source.status, "unavailable")
        self.assertTrue(projection.audio_only)
        paths = {stream.path_name: {"available": True, "tracks": [{"codec": "Opus"}]}}
        observe(paths)
        self.assertEqual(CatalogService().get(stream.id)[1].status, "live")
        PollerStatus.objects.all().delete()
        self.assertTrue(CatalogService().get(stream.id)[1].audio_only)
        self.assertEqual(CatalogService().get(stream.id)[1].status, "unknown")
        observe(paths)
        source, projection = CatalogService().get(stream.id)
        self.assertEqual(source.status, "fresh")
        self.assertTrue(projection.audio_only)
        self.assertEqual(projection.status, "live")

    @override_settings(
        PUBLIC_BASE_URL="http://testserver", MEDIAMTX_HLS_PUBLIC_BASE_URL="http://testserver/hls"
    )
    def test_same_origin_video_loads_through_local_player_with_strict_csp(self):
        stream = Stream.objects.create(path_name="live/video", media_kind=Stream.MediaKind.VIDEO)
        self.reconcile([stream.path_name])
        response = self.client.get(reverse("catalog:stream-detail", args=[stream.id]))
        self.assertContains(response, "<video")
        self.assertContains(response, 'data-source="http://testserver/hls/live/video/index.m3u8"')
        self.assertContains(response, "/static/catalog/vendor/js/hls.min.js")
        self.assertContains(response, "/static/catalog/js/player.js")
        self.assertContains(response, "data-unmute-button")
        self.assertContains(response, "data-live-edge-button")
        self.assertNotContains(response, "<iframe")
        csp = response.headers["Content-Security-Policy"]
        self.assertIn("frame-src 'none'", csp)
        self.assertNotIn("data:", csp)

    @override_settings(STREAM_HIDE_OFFLINE_AFTER_DAYS=14)
    def test_channels_not_live_for_long_leave_the_catalog_but_keep_their_page(self):
        def listed(**options):
            return sorted(stream.path_name for stream in CatalogService().list(**options).streams)

        self.reconcile(["live/old", "live/recent"])
        long_ago = datetime.now(UTC) - timedelta(days=15)
        Stream.objects.filter(path_name="live/old").update(last_seen_at=long_ago)
        self.reconcile([])
        self.assertEqual(listed(), ["live/recent"])
        self.assertEqual(listed(include_unseen=True), ["live/old", "live/recent"])
        old = Stream.objects.get(path_name="live/old")
        self.assertEqual(
            self.client.get(reverse("catalog:stream-detail", args=[old.id])).status_code, 200
        )
        PollerStatus.objects.all().delete()
        self.assertEqual(listed(), ["live/recent"])
        self.reconcile(["live/old"])
        self.assertEqual(listed(), ["live/old", "live/recent"])
        old.refresh_from_db()
        self.assertGreater(old.last_seen_at, long_ago)
        Stream.objects.filter(path_name="live/old").update(last_seen_at=long_ago)
        self.reconcile([])
        with self.settings(STREAM_HIDE_OFFLINE_AFTER_DAYS=0):
            self.assertEqual(listed(), ["live/old", "live/recent"])

    def test_thumbnail_304_does_not_read_file_bytes_and_preserves_cache_headers(self):
        stream = Stream.objects.create(path_name="live/video")
        thumbnail = write_thumbnail(stream.id, b"a frame")
        url = reverse("catalog:stream-thumbnail", args=[stream.id])
        response = self.client.get(url)
        self.assertEqual(response.content, b"a frame")
        self.assertEqual(response.headers["ETag"], f'"{thumbnail.etag}"')
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        max_age = min(30, settings.STREAM_THUMBNAIL_REFRESH_SECONDS)
        self.assertEqual(response.headers["Cache-Control"], f"public, max-age={max_age}")

        with patch("catalog.views.get_thumbnail", side_effect=AssertionError("read image on 304")):
            response = self.client.get(url, headers={"if-none-match": f'"{thumbnail.etag}"'})
        self.assertEqual(response.status_code, 304)
        self.assertEqual(response.headers["ETag"], f'"{thumbnail.etag}"')
        self.assertEqual(response.headers["Cache-Control"], f"public, max-age={max_age}")

    def test_homepage_never_spotlights_offline_or_duplicates_featured_channel(self):
        offline = Stream.objects.create(path_name="live/quiet", display_name="Quiet")
        self.reconcile([])
        response = self.client.get("/en/")
        self.assertNotContains(response, 'id="spotlight-stream-title"')
        self.assertContains(response, "No live channels right now")
        self.assertNotContains(response, "play.svg")

        # Single non-featured live stream appears once, no hero duplication.
        self.reconcile(["live/solo"])
        response = self.client.get("/en/")
        self.assertNotContains(response, 'id="spotlight-stream-title"')
        self.assertContains(response, "solo", count=1)

        # Two live streams: spotlight #1, put #2 in grid without duplicating #1.
        self.reconcile(["live/alpha", "live/beta"])
        Stream.objects.filter(path_name="live/beta").update(is_featured=True)
        response = self.client.get("/en/")
        self.assertContains(response, 'id="spotlight-stream-title"')
        self.assertEqual(response.context["spotlight"].path_name, "live/beta")
        self.assertEqual(
            [s.path_name for s in response.context["grid_live_streams"]], ["live/alpha"]
        )
        self.assertEqual(
            [s.path_name for s in response.context["inactive_streams"]],
            [offline.path_name, "live/solo"],
        )

    def test_home_fragment_appends_thumbnail_etag_so_live_frames_refresh_in_place(self):
        self.reconcile(["live/cam"])
        stream = Stream.objects.get(path_name="live/cam")
        thumb = write_thumbnail(stream.id, b"frame-1")
        response = self.client.get("/catalog-fragment/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"/streams/{stream.id}/thumbnail/?v={thumb.etag}")

    def test_stream_meta_fragment_refreshes_only_on_confirmed_transition_or_404(self):
        self.reconcile(["live/main", "live/side"])
        stream = Stream.objects.get(path_name="live/main")
        url = reverse("catalog:stream-meta-fragment", args=[stream.id])

        # Steady live state: OOB update without HX-Refresh.
        res = self.client.get(f"{url}?status=live&audio=0")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("HX-Refresh", res.headers)
        self.assertContains(res, "side")

        # Status outage: never interrupts playback with HX-Refresh.
        PollerStatus.objects.all().delete()
        res = self.client.get(f"{url}?status=live&audio=0")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("HX-Refresh", res.headers)

        # Fresh check confirming stream went offline triggers HX-Refresh.
        self.reconcile(["live/side"])
        res = self.client.get(f"{url}?status=live&audio=0")
        self.assertEqual(res.status_code, 204)
        self.assertEqual(res.headers["HX-Refresh"], "true")

        # Hidden or deleted stream triggers HX-Refresh.
        BlockedPath.objects.create(path_name=stream.path_name)
        res = self.client.get(f"{url}?status=offline&audio=0")
        self.assertEqual(res.status_code, 204)
        self.assertEqual(res.headers["HX-Refresh"], "true")

    def test_markdown_sanitizes_dangerous_schemes_and_adds_noopener(self):
        rendered = render_markdown(
            "[safe](https://ctrl-alt-gg.hu) "
            "[mail](mailto:hi@example.com) "
            "[smb](smb://server/share) "
            "[steam](steam://run/123) "
            "[js](javascript:alert(1)) "
            "![inline](data:image/png;base64,AAAA)"
        )
        self.assertIn('href="https://ctrl-alt-gg.hu"', rendered)
        self.assertIn('rel="noopener noreferrer"', rendered)
        self.assertIn('href="mailto:hi@example.com"', rendered)
        self.assertNotIn("smb://", rendered)
        self.assertNotIn("steam://", rendered)
        self.assertNotIn('href="javascript:', rendered)
        self.assertNotIn("<img", rendered)
        self.assertNotIn("data:image", rendered)

    @override_settings(PUBLIC_BASE_URL="https://streams.example.com")
    def test_pages_address_artwork_on_their_own_host_and_the_api_on_the_public_one(self):
        stream = Stream.objects.create(path_name="live/quiet")
        self.reconcile([])
        response = self.client.get("/")
        self.assertContains(response, 'src="/static/catalog/thumbnails/')
        self.assertNotContains(response, "https://streams.example.com/static/")
        api_thumbnail = self.client.get("/api/v1/streams/").json()["results"][0]["thumbnail_url"]
        self.assertTrue(
            api_thumbnail.startswith("https://streams.example.com/static/catalog/thumbnails/")
        )
        response = self.client.get(reverse("catalog:stream-thumbnail", args=[stream.id]))
        self.assertTrue(response.headers["Location"].startswith("/static/catalog/thumbnails/"))

    def test_unavailable_audio_is_never_labelled_offline(self):
        stream = Stream.objects.create(path_name="live/radio", media_kind=Stream.MediaKind.AUDIO)
        for prefix in ("", "/en"):
            with self.subTest(prefix=prefix):
                response = self.client.get(f"{prefix}/streams/{stream.id}/")
                with translation.override(response.wsgi_request.LANGUAGE_CODE):
                    self.assertContains(response, translation.gettext("Status cannot be confirmed"))
                    self.assertNotContains(response, translation.gettext("This station is offline"))

    def test_api_detail_list_and_tutorial_contracts(self):
        self.reconcile(["live/a", "live/b", "live/c"])
        stream = Stream.objects.first()
        for url in ("/api/v1/streams/", f"/api/v1/streams/{stream.pk}/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                body = response.json()
                for item in body.get("results", [body.get("result")]):
                    self.assertEqual(item["observed_at"], body["source"]["observed_at"])
                    self.assertTrue(item["watch_url"].startswith(settings.PUBLIC_BASE_URL))
        tutorial = self.client.get("/api/v1/tutorial/")
        self.assertEqual(tutorial.status_code, 200)
        self.assertEqual(tutorial.json()["stream_key_prefix"], "live/")

    def test_staff_patch_refuses_empty_null_or_unrecognized_fields(self):
        self.client.force_login(self.organizer())
        stream = Stream.objects.create(path_name="live/radio")
        url = reverse("catalog-api:stream-detail", args=[stream.id])
        for payload in (
            {},
            {"display_name": None},
            {"display_name": "new", "path_name": "changed"},
        ):
            self.assertEqual(
                self.client.patch(url, payload, content_type="application/json").status_code, 400
            )
        stream.refresh_from_db()
        self.assertEqual(stream.display_name, "")
