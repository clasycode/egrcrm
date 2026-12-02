"""Validate and apply active-register snapshots under the collector lease."""
import base64
import hashlib
import zlib
from itertools import islice
import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .egr import SourceError
from .leases import assert_current
from .models import ActiveSnapshot, CollectionJob, Company

MAX_BYTES = 20_000_000


def validate_members(rows):
    if not isinstance(rows, list) or not rows:
        raise SourceError('Пустой или некорректный снимок действующих субъектов.')
    members = set()
    for row in rows:
        value = row.get('ngrn') if isinstance(row, dict) else None
        if not re.fullmatch(r'[0-9]{9}', str(value)):
            raise SourceError('Недопустимый УНП в снимке. Предыдущий снимок сохранён.')
        members.add(str(value))
    return members


@transaction.atomic
def apply_snapshot(rows, lease, observed_at=None):
    assert_current(lease, lock=True)
    observed_at = observed_at or timezone.now()
    members = validate_members(rows)
    previous = ActiveSnapshot.objects.order_by('-observed_at', '-pk').first()
    if len(members) < settings.EGR_SNAPSHOT_MIN_UNIQUE:
        raise SourceError('Слишком мало уникальных УНП. Предыдущий снимок сохранён.')
    old = set(zlib.decompress(base64.b64decode(previous.members)).decode('ascii').splitlines()) if previous else members
    if previous:
        if observed_at <= previous.observed_at:
            raise SourceError('Дата снимка должна быть позже даты принятого снимка.')
        limit = settings.EGR_SNAPSHOT_MAX_CHANGE
        if max(len(members - old), len(old - members)) / len(old) > limit:
            raise SourceError('Состав снимка изменился сильнее допустимого. Предыдущий снимок сохранён.')
    canonical = '\n'.join(sorted(members))
    added, removed = members - old, old - members
    if len(added) + len(removed) > settings.EGR_SNAPSHOT_MAX_JOBS:
        raise SourceError('Слишком много изменений для одной очереди. Предыдущий снимок сохранён.')
    snapshot = ActiveSnapshot.objects.create(
        observed_at=observed_at, members=base64.b64encode(zlib.compress(canonical.encode('ascii'))).decode('ascii'), row_count=len(rows),
        unique_count=len(members), sha256=hashlib.sha256(canonical.encode('ascii')).hexdigest(),
        added_count=len(added), removed_count=len(removed),
    )
    for kind, unps in [('egr_add', added), ('egr_remove', removed)]:
        batch = (
            CollectionJob(key=f'{kind}:{snapshot.pk}:{unp}', kind=kind, unp=unp,
                          active_snapshot=snapshot, priority=15)
            for unp in sorted(unps)
        )
        while items := list(islice(batch, 500)):
            CollectionJob.objects.bulk_create(items)
    return snapshot


def classify(job, company, *, known_inactive=False):
    if job.kind == 'egr_remove':
        return 'not_seen'
    if known_inactive:
        return 'reactivated_or_status_changed'
    previous = ActiveSnapshot.objects.filter(observed_at__lt=job.active_snapshot.observed_at).order_by('-observed_at').only('observed_at').first()
    base = company.source_data.get('base', {})
    state = (base.get('nsi00219') or {}).get('nksost')
    if not previous or not company.registered_on or str(state) != '1' or company.kind not in (1, 2):
        return 'unknown_pending_review'
    observed_day = timezone.localdate(job.active_snapshot.observed_at)
    if company.registered_on > observed_day:
        return 'unknown_pending_review'
    if company.registered_on >= timezone.localdate(previous.observed_at):
        return 'new_registration'
    return 'existing_first_seen'
