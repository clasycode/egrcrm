"""Present source address fields without inferring geography or main activity."""
def address_text(record):
    def scalar(key):
        value = record.get(key)
        return str(value).strip() if isinstance(value,(str,int)) else ''
    parts = [scalar(key) for key in ['nindex','vregion','vdistrict','vnp','vulitsa']]
    soato = record.get('nsi00202')
    if not any(parts[1:4]) and isinstance(soato, dict) and isinstance(soato.get('vnsfull'), str):
        parts.insert(1, soato['vnsfull'])
    for key,label in [('vdom','д.'),('vkorp','корп.'),('vpom','пом.')]:
        if scalar(key): parts.append(f'{label} {scalar(key)}')
    parts.append(scalar('vadrprim'))
    return ', '.join(dict.fromkeys(part for part in parts if part))


def registry_profile(company, owner):
    from django.utils.dateparse import parse_datetime
    from .importer import local_date
    from .egr import SourceError

    def displayed_date(value):
        try:
            return local_date(value)
        except (ValueError, SourceError):
            return None

    labels = {
        'base': 'Общие сведения', 'names': 'Текущие названия',
        'current_addresses': 'Текущий адрес и контакты', 'activities': 'ОКЭД',
        'name_history': 'История названий', 'registry_events': 'Регистрационные события',
    }
    states = {
        'ok': 'Получено', 'no_data': 'ЕГР не предоставил данные', 'error': 'Ошибка обновления',
        'endpoint_unavailable': 'Метод недоступен', 'ambiguous': 'Несколько текущих записей',
    }
    data = company.source_data
    checks = data.get('section_checks', {})
    sections = []
    for key, label in labels.items():
        check = checks.get(key, {})
        sections.append({
            'label': label, 'state': states.get(check.get('state'), 'Не проверено'),
            'checked': parse_datetime(check['checked_at']) if check.get('checked_at') else None,
            'last_success': parse_datetime(check['last_success']) if check.get('last_success') else None,
        })
    history, events = [], []
    if company.kind != 2 or owner:
        for record in data.get('name_history', []):
            history.append({
                'ru': record.get('vnaim') or record.get('vfio') or record.get('vn'),
                'by': record.get('vnaimb') or record.get('vfiob') or record.get('vnb'),
                'start': displayed_date(record.get('dfrom')),
                'end': displayed_date(record.get('dto')),
                'active': record.get('cact') == '+',
            })
        for record in data.get('registry_events', []):
            event = record.get('nsi00223') or {}
            if not isinstance(event, dict):
                event = {}
            events.append({
                'id': record.get('ngr04004'), 'code': event.get('nkop'), 'label': event.get('vnop'),
                'date': displayed_date(record.get('dfrom')),
                'cancelled': bool(record.get('dto')), 'cancelled_on': displayed_date(record.get('dto')),
            })
        events.sort(key=lambda event: (event['date'] is not None, event['date']), reverse=True)
    from .models import CollectionJob
    observations = CollectionJob.objects.filter(
        unp=company.unp, kind__in=['egr_add', 'egr_remove'], active_snapshot__isnull=False,
    ).select_related('active_snapshot').defer('active_snapshot__members').order_by('-active_snapshot__observed_at')
    base = data.get('base', {})
    authority = base.get('nsi00212CRT') or {}
    return {
        'registry_sections': sections, 'registry_names': history, 'registry_events': events,
        'may_get_profile': company.kind != 2 or owner,
        'show_registry_address': company.kind != 2 or owner,
        'registry_authority': authority.get('vnuzp') if isinstance(authority, dict) else '',
        'registry_observation': observations.first() if company.country == 'BY' else None,
    }
