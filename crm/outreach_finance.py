"""Financial attribution for outreach reports."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from statistics import median

from django.db.models import OuterRef, Subquery, Sum
from django.utils import timezone

from .dashboard import bars
from .models import OutreachDeal, OutreachPayment


def money_totals(deals, payments, cohort_count):
    prices = defaultdict(list)
    paid = defaultdict(lambda: Decimal('0'))
    for deal in deals:
        prices[deal['currency']].append(deal['agreed_amount'])
    for payment in payments:
        paid[payment['deal__currency']] += payment['amount']
    cents = Decimal('0.01')
    return [{
        'currency': currency,
        'agreed': sum(prices[currency], Decimal('0')),
        'paid': paid[currency],
        'outstanding': sum(prices[currency], Decimal('0')) - paid[currency],
        'mean': (sum(prices[currency]) / len(prices[currency])).quantize(cents),
        'median': median(prices[currency]).quantize(cents),
        'per_hundred': (paid[currency] * 100 / cohort_count).quantize(cents),
    } for currency in sorted(prices)]


def finance_context(cohort, changes, outcomes, groups, start, end, today, valid, currency):
    client_changes = changes.filter(changes__status__after='Клиент').order_by('created_at', 'pk').values('created_at')
    client_outcomes = outcomes.filter(result='client').order_by('occurred_at', 'pk').values('occurred_at')
    companies = list(cohort.annotate(
        won_status_at=Subquery(client_changes[:1]), won_event_at=Subquery(client_outcomes[:1]),
    ).values('pk', 'first_sent', 'outreach_campaign', 'won_status_at', 'won_event_at'))
    deals = list(OutreachDeal.objects.filter(company__in=cohort.values('pk')).values(
        'company_id', 'agreed_amount', 'currency',
    ))
    past_payments = OutreachPayment.objects.filter(paid_on__lte=today)
    paid_cohort = list(past_payments.filter(deal__company__in=cohort.values('pk')).values(
        'deal__company_id', 'deal__currency',
    ).annotate(amount=Sum('amount')))
    in_period = past_payments.filter(paid_on__range=(start, end)) if valid else past_payments.none()
    payments_by_currency = list(in_period.values('deal__currency').annotate(amount=Sum('amount')).order_by('deal__currency'))
    currencies = [row['deal__currency'] for row in payments_by_currency]
    selected_currency = currency if currency in currencies else (currencies[0] if currencies else '')
    daily_payment = dict(in_period.filter(deal__currency=selected_currency).values('paid_on').annotate(amount=Sum('amount')).values_list('paid_on', 'amount'))
    payment_trend = bars([
        {'day': day, 'total': daily_payment.get(day, Decimal('0'))}
        for day in (start + timedelta(days=index) for index in range((end - start).days + 1))
    ]) if selected_currency else []

    negotiations = set(groups[1][2].values_list('pk', flat=True))
    deals_by_id = {deal['company_id']: deal for deal in deals}
    payment_by_id = defaultdict(list)
    for paid in paid_cohort:
        payment_by_id[paid['deal__company_id']].append(paid)
    comparisons = {'weeks': {}, 'campaigns': {}}
    days_to_deal = []
    won_with_amount = 0

    def accumulate(rows, key, company, won):
        row = rows.setdefault(key, {'key': key, 'contacted': 0, 'negotiations': 0, 'wins': 0, 'paid': defaultdict(lambda: Decimal('0'))})
        recent = timezone.localdate(company['first_sent'])
        row['age'] = min(row.get('age', (today - recent).days), (today - recent).days)
        row['contacted'] += 1
        row['negotiations'] += company['pk'] in negotiations
        row['wins'] += bool(won)
        for payment in payment_by_id[company['pk']]:
            row['paid'][payment['deal__currency']] += payment['amount']

    for company in companies:
        first_day = timezone.localdate(company['first_sent'])
        week = first_day - timedelta(days=first_day.weekday())
        won = min(filter(None, (company['won_status_at'], company['won_event_at'])), default=None)
        if won:
            days_to_deal.append((timezone.localdate(won) - first_day).days)
            won_with_amount += company['pk'] in deals_by_id
        accumulate(comparisons['weeks'], week, company, won)
        accumulate(comparisons['campaigns'], company['outreach_campaign'], company, won)

    for rows in comparisons.values():
        for row in rows.values():
            row['win_rate'] = round(100 * row['wins'] / row['contacted'], 1)
            row['paid'] = sorted(row['paid'].items())
    return {
        'cohort_money': money_totals(deals, paid_cohort, len(companies)),
        'payment_totals': payments_by_currency, 'payment_trend': payment_trend,
        'payment_peak': max(daily_payment.values(), default=0),
        'payment_currency': selected_currency, 'payment_currencies': currencies,
        'median_days_to_deal': median(days_to_deal) if days_to_deal else None,
        'won_with_amount': won_with_amount, 'won_total': len(days_to_deal),
        'weekly_comparison': sorted(comparisons['weeks'].values(), key=lambda row: row['key'], reverse=True),
        'campaign_comparison': sorted(comparisons['campaigns'].values(), key=lambda row: (-row['contacted'], row['key'])),
    }
