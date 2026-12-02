import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from crm.egr import SourceError
from crm.leases import acquire, release
from crm.state_snapshots import MAX_BYTES, apply_snapshot, validate_members


class Command(BaseCommand):
    help = 'Validate an active EGR snapshot file and optionally add its changes to the queue.'

    def add_arguments(self, parser):
        parser.add_argument('file', type=Path)
        parser.add_argument('--observed-at', help='ISO 8601 timestamp with timezone offset')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            observed = parse_datetime(options['observed_at']) if options['observed_at'] else timezone.now()
            if observed is None or timezone.is_naive(observed) or observed > timezone.now():
                raise ValueError('Укажите прошедшее время с часовым поясом.')
            with options['file'].open('rb') as source:
                body = source.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError('Снимок превышает 20 МБ.')
            rows = json.loads(body)
            members = validate_members(rows)
            if not options['apply']:
                self.stdout.write(f'Проверен формат: {len(rows)} строк, {len(members)} уникальных УНП.')
                return
            lease = acquire()
            if not lease:
                raise SourceError('Источник на паузе или занят. Повторите после освобождения.')
            try:
                snapshot = apply_snapshot(rows, lease, observed)
            finally:
                release(lease)
            self.stdout.write(f'Снимок {snapshot.pk}: добавлений {snapshot.added_count}, выбытий {snapshot.removed_count}.')
        except (OSError, ValueError, SourceError) as exc:
            raise CommandError(str(exc)) from exc
