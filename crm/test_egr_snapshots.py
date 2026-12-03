from datetime import datetime, timezone as utc
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from .egr import SourceError
from .jobs import run_one, schedule_due
from .leases import acquire, release
from .models import ActiveSnapshot, CollectionJob, CollectorSettings, Company
from .state_snapshots import apply_snapshot

A, B, C = '100000001', '100000002', '100000003'


def rows(*unps):
    return [{'ngrn': int(unp)} for unp in unps]


@override_settings(EGR_SNAPSHOT_MIN_UNIQUE=1)
class ActiveSnapshotTests(TestCase):
    def apply(self, records, minute):
        token = acquire()
        try:
            return apply_snapshot(records, token, datetime(2026, 11, 3, 10, minute, tzinfo=utc.utc))
        finally:
            release(token)

    @override_settings(EGR_SNAPSHOT_MAX_CHANGE=0.5)
    def test_baseline_diff_and_processing(self):
        baseline = self.apply(rows(A, A, B), 0)
        self.assertEqual((baseline.row_count, baseline.unique_count), (3, 2))
        self.assertFalse(CollectionJob.objects.exists())
        update = self.apply(rows(B, C, C), 1)
        self.assertEqual((update.added_count, update.removed_count), (1, 1))
        self.assertEqual(set(CollectionJob.objects.values_list('kind', 'unp')), {('egr_add', C), ('egr_remove', A)})
        added = CollectionJob.objects.get(kind='egr_add')
        added.state = 'running'
        added.save(update_fields=['state'])

        def get(method, unp):
            if method == 'getBaseInfoByRegNum':
                return [{'ngrn': unp, 'dfrom': '2026-11-02T21:00:00Z',
                         'nsi00211': {'nvob': 1}, 'nsi00219': {'nksost': 1}}]
            return []

        with patch('crm.jobs.Client') as client:
            client.return_value.get.side_effect = get
            self.assertTrue(run_one(added.pk))
            self.assertTrue(run_one(CollectionJob.objects.get(kind='egr_remove').pk))
            self.assertFalse(run_one())
        added.refresh_from_db()
        self.assertEqual(added.classification, 'new_registration')
        self.assertEqual(Company.objects.get(unp=A).egr_state, '1')
        self.assertEqual(CollectionJob.objects.count(), 2)

    def test_invalid_or_anomalous_snapshot_keeps_baseline(self):
        baseline = self.apply(rows(A, B), 0)
        for records in ([], [{'ngrn': 'bad'}], rows(C)):
            with self.assertRaises(SourceError):
                self.apply(records, 1)
        self.assertEqual(list(ActiveSnapshot.objects.all()), [baseline])
        self.assertFalse(CollectionJob.objects.exists())

    @override_settings(EGR_LIVE_SNAPSHOTS=True)
    def test_schedule_enqueues_once_after_minsk_time(self):
        CollectorSettings.objects.create(enabled=True)
        for hour in (5, 6, 7):
            schedule_due(datetime(2026, 11, 3, hour, tzinfo=utc.utc))
        self.assertEqual(CollectionJob.objects.get().key, 'active:2026-11-03')

    @override_settings(EGR_SNAPSHOT_MAX_CHANGE=1)
    def test_snapshot_and_jobs_commit_together(self):
        baseline = self.apply(rows(A, B), 0)
        with patch('crm.state_snapshots.CollectionJob.objects.bulk_create', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):
                self.apply(rows(B, C), 1)
        self.assertEqual(list(ActiveSnapshot.objects.all()), [baseline])
        self.assertFalse(CollectionJob.objects.exists())
        update = self.apply(rows(B, C), 1)
        self.assertEqual(CollectionJob.objects.filter(active_snapshot=update).count(), 2)

    @override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
    def test_owner_can_upload_file_without_triggering_a_network_request(self):
        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(get_user_model().objects.create_user('snapshot-owner', is_staff=True))
        with patch('crm.egr.urlopen') as open_url:
            response = self.client.post('/imports/', {
                'action': 'snapshot_file',
                'snapshot': SimpleUploadedFile('active.json', b'[{"ngrn":100000001}]'),
                'observed_at': '2026-11-29T23:26',
            })
        open_url.assert_not_called()
        self.assertRedirects(response, '/imports/?tab=progress')
        self.assertEqual(ActiveSnapshot.objects.get().unique_count, 1)
        self.assertFalse(CollectionJob.objects.exists())
        self.assertContains(self.client.get('/imports/'), 'Последний снимок')

    @override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, EGR_LEGACY_PERIOD=False)
    def test_old_404_is_explained_and_cannot_be_queued_again(self):
        from datetime import date
        from django.contrib.auth import get_user_model
        from .models import ImportDay

        self.client.force_login(get_user_model().objects.create_user('legacy-owner', is_staff=True))
        day = ImportDay.objects.create(day=date(2026, 11, 28), state='error', error='HTTP 404')
        job = CollectionJob.objects.create(key='day:2026-11-28', kind='day', day=day,
                                           state='error', attempts=3, message='HTTP 404')
        for path in ('/imports/?tab=progress', '/imports/jobs/', f'/jobs/{job.pk}/'):
            response = self.client.get(path)
            self.assertContains(response, 'Импортировать снимок ЕГР')
            self.assertNotContains(response, 'value="retry"')
        response = self.client.post('/imports/', {'action': 'retry', 'job': job.pk}, follow=True)
        self.assertContains(response, 'Сбор по датам отключён')
        job.refresh_from_db()
        self.assertEqual((job.state, job.attempts, job.message), ('error', 3, 'HTTP 404'))

    @override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, EGR_LIVE_SNAPSHOTS=False)
    def test_owner_can_request_one_snapshot_without_enabling_schedule(self):
        from django.contrib.auth import get_user_model

        self.client.force_login(get_user_model().objects.create_user('daily-owner', is_staff=True))
        self.assertContains(self.client.get('/imports/'), 'Обновить список из ЕГР')
        for _ in range(2):
            self.client.post('/imports/', {'action': 'snapshot_fetch'})
        job = CollectionJob.objects.get(kind='snap_now')
        with patch('crm.jobs.Client') as client:
            client.return_value.get.return_value = rows(A, B)
            self.assertTrue(run_one(job.pk))
            client.return_value.get.assert_called_once_with('getRegNumByState', 1)
        self.client.post('/imports/', {'action': 'snapshot_fetch'})
        job.refresh_from_db()
        self.assertEqual(job.state, 'done')
        self.assertEqual(ActiveSnapshot.objects.count(), 1)
        self.assertFalse(CollectorSettings.objects.get().enabled)

    @override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, EGR_LIVE_SNAPSHOTS=True)
    def test_schedule_creates_visible_job_after_legacy_marker(self):
        from datetime import date, time
        from django.contrib.auth import get_user_model

        self.client.force_login(get_user_model().objects.create_user('history-owner', is_staff=True))
        CollectorSettings.objects.create(enabled=True, run_at=time(12, 42), last_scheduled=date(2026, 12, 3))
        schedule_due(datetime(2026, 12, 3, 9, 41, tzinfo=utc.utc))
        self.assertFalse(CollectionJob.objects.exists())
        for minute in (42, 43):
            schedule_due(datetime(2026, 12, 3, 9, minute, tzinfo=utc.utc))
        self.assertEqual(CollectionJob.objects.get().key, 'active:2026-12-03')
        self.assertContains(self.client.get('/runs/'), 'По расписанию')
