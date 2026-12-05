"""Closing and reporting for the sales board."""
from datetime import datetime, time, timedelta
from hashlib import sha256

from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.db.models.functions import TruncDate
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .access import allowed
from .dashboard import DashboardPeriod, bars
from .models import Audit, Company, Interaction


def search_companies(rows, text):
    return rows.filter(Q(search_name__contains=text.casefold()) | Q(unp__icontains=text)) if text else rows


@allowed
def close_waiting(request):
    if request.method not in ('GET', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])
    data = request.POST if request.method == 'POST' else request.GET
    q = data.get('q', '').strip()
    column_q = data.get('column_q', '').strip()[:150]
    waiting = Company.objects.filter(
        admitted_at__isnull=False, status='В работе', reply_state='waiting', outreach_closed_at__isnull=True,
    )
    selected = search_companies(search_companies(waiting, q), column_q).order_by('pk')
    if request.method == 'POST':
        selected = selected.select_for_update()
    ids = list(selected.values_list('pk', flat=True))
    fingerprint = sha256(','.join(map(str, ids)).encode('ascii')).hexdigest()
    payload = {'user': request.user.pk, 'q': q, 'column_q': column_q, 'ids': fingerprint}
    salt = 'crm.outreach.close'
    status = 200
    if request.method == 'POST':
        try:
            confirmed = signing.loads(request.POST.get('token', ''), salt=salt, max_age=900)
        except signing.BadSignature:
            confirmed = None
        if confirmed == payload and ids:
            moment = timezone.now()
            selected.update(outreach_closed_at=moment)
            Audit.objects.bulk_create([
                Audit(company_id=pk, actor=request.user, changes={'outreach_closed_at': 'Закрыто без продолжения'})
                for pk in ids
            ], batch_size=500)
            messages.success(request, f'Закрыто без продолжения: {len(ids)}.')
            return redirect('/outreach/closed/')
        status = 409
        messages.error(request, 'Список изменился или подтверждение истекло. Проверьте текущий состав.')
    return render(request, 'crm/outreach_close.html', {
        'q': q, 'column_q': column_q, 'count': len(ids),
        'token': signing.dumps(payload, salt=salt),
    }, status=status)


@allowed
def closed_outreach(request):
    closed = Company.objects.filter(outreach_closed_at__isnull=False)
    if request.method == 'POST':
        if request.POST.get('batch'):
            try:
                stamp = parse_datetime(request.POST['batch'])
            except ValueError:
                stamp = None
            if stamp is None or timezone.is_naive(stamp):
                messages.error(request, 'Не удалось определить группу закрытия.')
                return redirect('/outreach/closed/')
            rows = closed.filter(outreach_closed_at=stamp)
        else:
            company = get_object_or_404(closed, pk=request.POST.get('company'))
            rows = closed.filter(pk=company.pk)
        ids = list(rows.select_for_update().values_list('pk', flat=True))
        rows.update(outreach_closed_at=None)
        Audit.objects.bulk_create([
            Audit(company_id=pk, actor=request.user, changes={'outreach_closed_at': 'Возвращено в обращения'})
            for pk in ids
        ], batch_size=500)
        messages.success(request, f'Возвращено в обращения: {len(ids)}.')
        return redirect('/outreach/closed/')
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET', 'POST'])
    q = request.GET.get('q', '').strip()
    latest = closed.order_by('-outreach_closed_at').values_list('outreach_closed_at', flat=True).first()
    return render(request, 'crm/outreach_closed.html', {
        'rows': Paginator(search_companies(closed, q).order_by('-outreach_closed_at', '-pk'), 50).get_page(request.GET.get('page')),
        'latest_batch': latest.isoformat() if latest else '',
        'latest_count': closed.filter(outreach_closed_at=latest).count() if latest else 0,
        'q': q,
    })


@allowed
def outreach_analytics(request):
    today = timezone.localdate()
    days = int(request.GET.get('days')) if request.GET.get('days') in ('7', '30', '90') else 30
    start, end = today - timedelta(days=days - 1), today
    if 'start' in request.GET or 'end' in request.GET:
        form = DashboardPeriod(request.GET)
    else:
        form = DashboardPeriod({'start': start, 'end': end})
    valid = form.is_valid()
    if valid:
        start, end = form.cleaned_data['start'], form.cleaned_data['end']
    lower = timezone.make_aware(datetime.combine(start, time.min))
    upper = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
    sent = Interaction.objects.filter(kind='message', occurred_at__lte=timezone.now())
    first = sent.filter(company=OuterRef('pk')).order_by('occurred_at', 'pk').values('occurred_at')[:1]
    cohort = Company.objects.annotate(first_sent=Subquery(first)).filter(first_sent__gte=lower, first_sent__lt=upper)
    if not valid:
        cohort = cohort.none()
    outcomes = Interaction.objects.filter(
        company=OuterRef('pk'), occurred_at__gte=OuterRef('first_sent'), occurred_at__lte=timezone.now(),
    )
    changes = Audit.objects.filter(
        company=OuterRef('pk'), created_at__gte=OuterRef('first_sent'), created_at__lte=timezone.now(),
    )
    sent_total = cohort.count()
    groups = [
        ('contacted', 'Компаний с первым обращением', cohort),
        ('negotiation', 'Дошли до переговоров', cohort.filter(Exists(changes.filter(changes__status__after='Переговоры')) | Exists(outcomes.filter(result='negotiation')))),
        ('client', 'Стали клиентами', cohort.filter(Exists(changes.filter(changes__status__after='Клиент')) | Exists(outcomes.filter(result='client')))),
        ('answered', 'Отмечен ответ', cohort.filter(Exists(outcomes.filter(Q(kind='reply') | Q(result='answered'))))),
        ('closed', 'Сейчас закрыты без продолжения', cohort.filter(outreach_closed_at__gte=F('first_sent'))),
    ]
    metrics = bars([
        {'key': key, 'label': label, 'total': sent_total if key == 'contacted' else rows.count()}
        for key, label, rows in groups
    ], sent_total)
    group = request.GET.get('metric')
    detail = next(((label, rows) for key, label, rows in groups if key == group), None)
    activity = sent.filter(occurred_at__gte=lower, occurred_at__lt=upper) if valid else sent.none()
    daily = activity.order_by().annotate(day=TruncDate('occurred_at')).values('day').annotate(total=Count('pk'))
    daily_totals = {item['day']: item['total'] for item in daily}
    trend = bars([
        {'day': day, 'total': daily_totals.get(day, 0)}
        for day in (start + timedelta(days=index) for index in range((end - start).days + 1))
    ]) if valid else []
    params = request.GET.copy()
    params.pop('page', None)
    params.pop('metric', None)
    return render(request, 'crm/outreach_analytics.html', {
        'period': form, 'metrics': metrics, 'cohort_count': sent_total, 'trend': trend, 'activity_count': sum(daily_totals.values()),
        'period_query': params.urlencode(), 'detail_label': detail[0] if detail else '',
        'rows': Paginator(detail[1].order_by('-first_sent', 'pk'), 50).get_page(request.GET.get('page')) if detail else None,
    })
