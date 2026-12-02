from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .models import Company, Contact, Candidate, Activity, SourceSnapshot
from .egr import EndpointUnavailable, InvalidResponse, SourceCancelled, SourceError, SourcePaused

def local_date(value):
    if not value: return None
    if not isinstance(value,str): raise SourceError('Неожиданный формат даты ЕГР')
    if len(value) < 10:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError as exc:
        raise InvalidResponse('Некорректная дата ЕГР') from exc
    return parsed.astimezone(ZoneInfo('Europe/Minsk')).date() if parsed.tzinfo else parsed.date()

def reference(record,key):
    value=record.get(key)
    if value is None: return {}
    if not isinstance(value,dict): raise SourceError('Неожиданный формат '+key)
    return value

def ensure_active(client):
    # A real client locks the source row until this short persistence transaction commits.
    check=getattr(client,'ensure_active',None)
    if check: check(lock=True)

def discover(client,day):
    date = day.day.strftime('%d.%m.%Y')
    records = client.get('getBaseInfoByPeriod',date,date)
    ids = []
    for record in records:
        if reference(record,'nsi00208').get('nkscrt') != 1: continue
        if local_date(record.get('dfrom')) != day.day: continue
        if reference(record,'nsi00211').get('nkvob') not in (1,2): continue
        unp = str(record.get('ngrn',''))
        if not unp.isdigit(): raise SourceError('Недопустимый УНП в выборке')
        ids.append(unp)
    with transaction.atomic():
        ensure_active(client)
        for unp in ids: Candidate.objects.get_or_create(day=day,unp=unp)
        day.discovered = True
        day.save(update_fields=['discovered','updated_at'])

def current_records(records):
    # Missing activity markers occur in older endpoint responses.
    return [record for record in records if record.get('cact') != '-' and
            (record.get('cact') == '+' or not record.get('dto'))]


def enrich(client,unp,*,base_only=False,include_history=False):
    base = client.get('getBaseInfoByRegNum',unp)
    if not base:
        raise SourceError('ЕГР не предоставил базовые сведения по этому УНП.')
    if len(base)!=1 or str(base[0].get('ngrn'))!=unp:
        raise InvalidResponse('Базовая запись не соответствует УНП или неоднозначна.')
    base = base[0]
    kind_ref = reference(base,'nsi00211')
    kind = str(kind_ref.get('nkvob') or kind_ref.get('nvob'))
    kind = int(kind) if kind in ('1', '2') else 0
    registered_on = local_date(base.get('dfrom'))
    sections = {'base': base}
    outcomes = {'base': 'ok'}

    def fetch(key, method):
        try:
            records = client.get(method, unp)
            if any(str(record.get('ngrn')) != unp for record in records):
                raise InvalidResponse('Чужой УНП в ответе обогащения')
        except (SourcePaused, SourceCancelled):
            raise
        except SourceError as exc:
            outcomes[key] = 'endpoint_unavailable' if isinstance(exc, EndpointUnavailable) else 'error'
            return []
        if key == 'current_addresses' and any(
            row.get(field) is not None and not isinstance(row[field], str)
            for row in records for field in ('vtels', 'vemail', 'vsite', 'vfax')
        ):
            outcomes[key] = 'error'
            return []
        sections[key] = records
        active = current_records(records) if key in ('names', 'current_addresses', 'activities') else records
        outcomes[key] = 'ok' if active else 'no_data'
        if key in ('names', 'current_addresses', 'activities') and len(active) > 1:
            outcomes[key] = 'ambiguous'
        return records

    names = [] if base_only else current_records(fetch('names', 'getShortInfoByRegNum'))
    if not base_only and not any(record.get('vnaim') or record.get('vfn') or record.get('vfio') or record.get('vn') for record in names):
        if kind in (1, 2):
            names = current_records(fetch('names', 'getJurNamesByRegNum' if kind == 1 else 'getIPFIOByRegNum'))
    current, history, activities = [], [], []
    if not base_only:
        current = current_records(fetch('current_addresses', 'getAddressByRegNum'))
        activities = current_records(fetch('activities', 'getVEDByRegNum'))
        if settings.EGR_LEGACY_PERIOD:
            history = fetch('address_history', 'getAllAddressByRegNum')
        if include_history and kind in (1, 2):
            fetch('name_history', 'getAllJurNamesByRegNum' if kind == 1 else 'getAllIPFIOByRegNum')
            records = fetch('registry_events', 'getEventByRegNum')
            events = {}
            for record in records:
                event_id = str(record.get('ngr04004', ''))
                if event_id.isascii() and event_id.isdecimal():
                    events.setdefault(event_id, []).append(record)
            if any(not str(record.get('ngr04004', '')) in events for record in records):
                sections.pop('registry_events', None)
                outcomes['registry_events'] = 'error'
            elif records:
                # Keep conflicting versions of the same ID and collapse only identical rows.
                sections['registry_events'] = [
                    record for group in events.values() for index, record in enumerate(group)
                    if record not in group[:index]
                ]
    if any(record.get(key) is not None and not isinstance(record[key], str)
           for record in names for key in ('vnaim', 'vfn', 'vfio', 'vn')):
        sections.pop('names', None)
        outcomes['names'] = 'error'
        names = []
    name_values = {value for r in names if (value := r.get('vnaim') or r.get('vfn') or r.get('vfio') or r.get('vn'))}
    name = next(iter(name_values)) if len(name_values) == 1 else ''
    if len(name_values) > 1:
        outcomes['names'] = 'ambiguous'
    activity_values = []
    try:
        for record in activities:
            definition = record.get('nsi00114')
            if not isinstance(definition,dict): raise SourceError('В ответе ОКЭД отсутствует справочник nsi00114')
            raw_code = definition.get('vkvdn')
            if not isinstance(raw_code,(str,int)) or isinstance(raw_code,bool) or not str(raw_code).strip():
                raise SourceError('В ответе ОКЭД отсутствует код vkvdn')
            activity_name = definition.get('vnvdnp') or ''
            if not isinstance(activity_name,str): raise SourceError('Неожиданный формат названия деятельности')
            if str(raw_code).strip() == '00000': continue
            activity_values.append((str(raw_code).strip(),activity_name,record))
    except SourceError:
        sections.pop('activities', None)
        outcomes['activities'] = 'error'
    with transaction.atomic():
        ensure_active(client)
        from .business import status_choices
        company,created = Company.objects.get_or_create(country='BY',unp=unp,defaults={'kind':kind,'status':status_choices()[0][0]})
        company=Company.objects.select_for_update().get(pk=company.pk)
        old_data=company.source_data
        company.kind = kind
        if name:
            company.name = name
        company.registered_on = registered_on
        checked_at = timezone.now()
        company.source_data = {**old_data, **sections}
        previous_checks = old_data.get('section_checks', {})
        company.source_data['section_checks'] = {
            **previous_checks, **{key: {
                'state': state, 'checked_at': checked_at.isoformat(),
                'last_success': checked_at.isoformat() if state in ('ok', 'no_data', 'ambiguous') else previous_checks.get(key, {}).get('last_success'),
            } for key, state in outcomes.items()},
        }
        import hashlib,json
        def fingerprint(value):
            stable = {key: data for key, data in value.items() if key != 'section_checks'}
            return hashlib.sha256(json.dumps(stable,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        if old_data and not company.snapshots.exists():
            SourceSnapshot.objects.create(company=company,fingerprint=fingerprint(old_data),data=old_data)
        if not old_data or fingerprint(old_data)!=fingerprint(company.source_data):
            SourceSnapshot.objects.create(company=company,fingerprint=fingerprint(company.source_data),data=company.source_data)
            if not created: company.source_changed_at=timezone.now()
        if 'current_addresses' in sections:
            for field, key in [('region', 'vregion'), ('city', 'vnp'), ('district', 'vdistrict')]:
                values = {str(record[key]) for record in current if record.get(key)}
                setattr(company, field, next(iter(values)) if len(values) == 1 else '')
        company.egr_state=str(reference(base,'nsi00219').get('vnsostk') or reference(base,'nsi00219').get('nksost') or '')
        if 'activities' in sections:
            company.activities.update(current=False)
            for code,activity_name,record in activity_values:
                Activity.objects.update_or_create(company=company,code=code,name=activity_name,defaults={'current':True,'search_name':activity_name.casefold(),'source_data':record})
            company.activity_checked_at = checked_at
        if 'current_addresses' in sections:
            company.contacts.filter(source='ЕГР').update(current=False)
        from .normalization import normalized_contact,contact_parts
        for records,is_current in [(history,False),(current,True)]:
            for record in records:
                for field,contact_kind in [('vtels','phone'),('vemail','email'),('vsite','site'),('vfax','fax')]:
                    raw = record.get(field)
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    for part in contact_parts(contact_kind,raw):
                        normalized = normalized_contact(contact_kind, part)
                        if normalized and Contact.objects.filter(company=company, kind=contact_kind,
                                                                 source='ЕГР', normalized=normalized,
                                                                 current=True).exclude(raw=part).exists():
                            continue
                        contact,new_contact = Contact.objects.get_or_create(company=company,kind=contact_kind,raw=part,source='ЕГР',defaults={'current':is_current,'source_data':record,'original_line':raw,'normalized':normalized})
                        if not new_contact and (is_current or not contact.current):
                            contact.current=is_current
                            contact.source_data=record
                            contact.normalized=normalized
                            contact.original_line=raw
                            contact.save(update_fields=['current','source_data','last_seen','normalized','original_line'])
        eligible = company.contacts.filter(kind='phone',current=True).exists() or (kind==1 and company.contacts.filter(kind='email',current=True).exists())
        if base_only:
            company.save(update_fields=['kind','registered_on','source_data','egr_state','source_changed_at'])
            return company
        if eligible and company.admitted_at is None: company.admitted_at = timezone.now()
        if eligible:
            company.next_contact_check=None
        elif company.first_no_contacts is None:
            company.first_no_contacts=timezone.now()
            company.next_contact_check=company.first_no_contacts+timedelta(days=7)
        # Only source-owned fields: concurrent/manual CRM edits are never saved from this instance.
        company.save(update_fields=['kind','name','registered_on','source_data','activity_checked_at','region','city','district','egr_state','source_changed_at','admitted_at','first_no_contacts','next_contact_check','search_name'])
    return company
