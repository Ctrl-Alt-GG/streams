"""
PostgreSQL integration tests (`manage.py test catalog --tag integration
--settings=config.settings.integration`): concurrent writes, advisory locks between sessions,
and migrations of existing rows.
"""

import threading
from datetime import UTC, datetime
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, tag

from catalog.api.endpoints import StreamOverlayIn, apply_stream_overlay
from catalog.models import Stream
from catalog.services.locks import reconcile_lock
from catalog.services.observations import MediaTrack, Observation, PathObservation
from catalog.services.reconciliation import record_observation

DEPLOYED_POSTGRES = settings.DATABASES["default"]["ENGINE"].endswith("postgresql")
needs_postgres = skipUnless(DEPLOYED_POSTGRES, "needs PostgreSQL (config.settings.integration)")
WAIT = 10


def in_thread(work) -> threading.Thread:
    """Run `work` in its own thread with its own database connection."""

    def run():
        try:
            work()
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def edit(stream_id, loaded: threading.Event, go_on: threading.Event, **fields):
    def work():
        copy = Stream.objects.get(pk=stream_id)
        loaded.set()
        go_on.wait(WAIT)
        apply_stream_overlay(copy, StreamOverlayIn.model_validate(fields))

    return work


@tag("integration")
@needs_postgres
class ConcurrentWriteTests(TransactionTestCase):
    def test_an_edit_and_a_check_at_the_same_time_keep_each_others_fields(self):
        stream = Stream.objects.create(path_name="live/main")
        loaded, checked = threading.Event(), threading.Event()
        thread = in_thread(edit(stream.pk, loaded, checked, description="Finals at 18:00"))
        self.assertTrue(loaded.wait(WAIT))
        tracks = (MediaTrack(codec="Opus"),)
        observed_at = datetime.now(UTC)
        record_observation(
            Observation(
                observed_at=observed_at,
                paths={"live/main": PathObservation(available=True, tracks=tracks)},
            )
        )
        checked.set()
        thread.join(WAIT)
        stream.refresh_from_db()
        self.assertEqual(stream.description, "Finals at 18:00")
        self.assertEqual(stream.media_kind, Stream.MediaKind.AUDIO)
        self.assertTrue(stream.is_live)
        self.assertEqual(stream.last_seen_at, observed_at)

    def test_creation_between_read_and_insert_keeps_the_other_writers_overlay(self):
        bulk_create = Stream.objects.bulk_create
        created = []

        def insert_after_another_writer(rows, **kwargs):
            def create():
                created.append(
                    Stream.objects.create(
                        path_name="live/main", display_name="Main stage", description="Finals"
                    )
                )

            writer = in_thread(create)
            writer.join(WAIT)
            self.assertFalse(writer.is_alive())
            self.assertEqual(rows[0].media_kind, Stream.MediaKind.AUDIO)
            return bulk_create(rows, **kwargs)

        observed_at = datetime.now(UTC)
        with patch.object(Stream.objects, "bulk_create", side_effect=insert_after_another_writer):
            record_observation(
                Observation(
                    observed_at=observed_at,
                    paths={
                        "live/main": PathObservation(
                            available=True, tracks=(MediaTrack(codec="Opus"),)
                        )
                    },
                )
            )
        stream = Stream.objects.get()
        self.assertEqual(stream.pk, created[0].pk)
        self.assertEqual((stream.display_name, stream.description), ("Main stage", "Finals"))
        self.assertEqual(stream.last_seen_at, observed_at)
        self.assertEqual(stream.media_kind, Stream.MediaKind.AUDIO)

    def test_two_organizers_editing_different_fields_keep_both(self):
        stream = Stream.objects.create(path_name="live/main")
        first_loaded, second_loaded, go_on = threading.Event(), threading.Event(), threading.Event()
        threads = [
            in_thread(edit(stream.pk, first_loaded, go_on, display_name="Main stage")),
            in_thread(edit(stream.pk, second_loaded, go_on, description="Finals at 18:00")),
        ]
        self.assertTrue(first_loaded.wait(WAIT) and second_loaded.wait(WAIT))
        go_on.set()
        for thread in threads:
            thread.join(WAIT)
        stream.refresh_from_db()
        self.assertEqual(
            (stream.display_name, stream.description), ("Main stage", "Finals at 18:00")
        )


@tag("integration")
@needs_postgres
class PostgresAdvisoryLockTests(TransactionTestCase):
    def acquired_elsewhere(self) -> bool:
        result = []

        def work():
            with reconcile_lock() as acquired:
                result.append(acquired)

        thread = in_thread(work)
        thread.join(WAIT)
        return result[0]

    def test_one_session_at_a_time_holds_the_advisory_lock(self):
        with reconcile_lock() as acquired:
            self.assertTrue(acquired)
            self.assertFalse(self.acquired_elsewhere())
        self.assertTrue(self.acquired_elsewhere())


@tag("integration")
@needs_postgres
class MigrationTests(TransactionTestCase):
    before_media_kinds = (("catalog", "0004_alter_stream_id"),)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_streams_keep_their_rows_and_count_as_seen_when_migrated(self):
        executor = MigrationExecutor(connection)
        executor.migrate(list(self.before_media_kinds))
        old_apps = executor.loader.project_state(list(self.before_media_kinds)).apps
        old_apps.get_model("catalog", "Stream").objects.create(
            path_name="live/old", display_name="Old"
        )
        migrated_at = datetime.now(UTC)
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        stream = Stream.objects.get(path_name="live/old")
        self.assertEqual(stream.display_name, "Old")
        self.assertEqual(stream.media_kind, Stream.MediaKind.UNKNOWN)
        self.assertFalse(stream.is_live)
        self.assertFalse(stream.is_featured)
        self.assertEqual(stream.tracks, [])
        self.assertGreaterEqual(stream.last_seen_at, migrated_at)
        self.assertIsNone(Stream.objects.create(path_name="live/new").last_seen_at)
