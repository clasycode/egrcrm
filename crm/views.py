from .access import allowed,owner_only
from django.shortcuts import render, get_object_or_404, redirect
from django.db.models import Q
from django.db import transaction
from django.utils import timezone
from .models import Company, Audit, ImportDay,RunCompany
from .business import status_choices,team,PHONE_RESULTS

def company_query(request):
    from datetime import date
    rows = Company.objects.filter(admitted_at__isnull=False).select_related('owner').prefetch_related('contacts','activities')
    q = request.GET.get('q','').strip()
    from .normalization import search_contact
    if q:
        matches = Q(unp__icontains=q) | Q(search_name__contains=q.casefold()) | Q(contacts__raw__icontains=q)
        if normalized := search_contact(q):
            matches |= Q(contacts__normalized__contains=normalized)
        rows = rows.filter(matches).distinct()
    if request.GET.get('new'): rows = rows.filter(status='Новая')
    if request.GET.get('unviewed')=='1':rows=rows.filter(viewed_at__isnull=True)
    if request.GET.get('unprocessed')=='1': rows=rows.exclude(reviews__user=request.user)
    if request.GET.get('kind') in ('1','2'): rows=rows.filter(kind=int(request.GET['kind']))
    if request.GET.get('status'): rows=rows.filter(status=request.GET['status'])
    if request.GET.get('reply') in ('waiting','answered','no_reply'):rows=rows.filter(status='В работе',reply_state=request.GET['reply'])
    if request.GET.get('allowed')=='1' or request.GET.get('outreach')=='1':
        rows=rows.filter(do_not_contact=False).exclude(contacts__do_not_contact=True)
    for key in ['region','city','district','egr_state']:
        if request.GET.get(key):
            choices=Company.objects.exclude(**{key:''}).values_list(key,flat=True).distinct()
            matched=[value for value in choices if value.casefold()==request.GET[key].strip().casefold()]
            rows=rows.filter(**{key+'__in':matched})
    if request.GET.get('owner','').isdigit(): rows=rows.filter(owner_id=int(request.GET['owner']))
    if request.GET.get('verification'): rows=rows.filter(contacts__verification=request.GET['verification']).distinct()
    if request.GET.get('task')=='overdue': rows=rows.filter(tasks__completed_at__isnull=True,tasks__due_at__lt=timezone.now()).distinct()
    elif request.GET.get('task')=='open': rows=rows.filter(tasks__completed_at__isnull=True,tasks__pk__isnull=False).distinct()
    if request.GET.get('changed')=='1':
        from django.db.models import F
        rows=rows.filter(source_changed_at__isnull=False).filter(Q(source_change_seen_at__isnull=True)|Q(source_changed_at__gt=F('source_change_seen_at')))

    for key,lookup in [('start','registered_on__gte'),('end','registered_on__lte')]:
        try: value=date.fromisoformat(request.GET.get(key,''))
        except ValueError: continue
        rows=rows.filter(**{lookup:value})
    if request.GET.get('contact') in ('phone','email','site') or request.GET.get('current')=='1':
        filters={}
        if request.GET.get('contact') in ('phone','email','site'): filters['contacts__kind']=request.GET['contact']
        if request.GET.get('current') == '1': filters['contacts__current']=True
        rows=rows.filter(**filters).distinct()
    from .forms import ActivityFilterForm
    from .models import Activity, Candidate
    activity_form=ActivityFilterForm(request.GET)
    if not activity_form.is_valid(): return rows.none()
    data=activity_form.cleaned_data
    matching=Activity.objects.filter(current=True)
    if data['oked']:
        codes=Q()
        for code in data['oked']: codes |= Q(code__startswith=code)
        matching=matching.filter(codes)
    if data['activity']: matching=matching.filter(search_name__contains=data['activity'].strip().casefold())
    if data['oked'] or data['activity']: rows=rows.filter(pk__in=matching.values('company_id'))
    if data['exclude_oked']:
        codes=Q()
        for code in data['exclude_oked']: codes |= Q(code__startswith=code)
        rows=rows.exclude(pk__in=Activity.objects.filter(codes,current=True).values('company_id'))
    if request.GET.get('observation', '').isdigit():
        from .models import CollectionJob
        observed = CollectionJob.objects.filter(
            active_snapshot_id=request.GET['observation'], classification='new_registration', state='done',
        )
        rows = rows.filter(pk__in=observed.values('company_id'))
    if request.GET.get('day'):
        try: day_id=int(request.GET['day'])
        except ValueError: return rows.none()
        rows=rows.filter(unp__in=Candidate.objects.filter(day_id=day_id,state='done').values('unp'))
    if request.GET.get('run','').isdigit():
        from .models import CollectionRun
        run=CollectionRun.objects.filter(pk=int(request.GET['run'])).first()
        if run and run.finished_at: rows=rows.filter(pk__in=RunCompany.objects.filter(run=run).values('company_id'))
        elif run: rows=rows.filter(unp__in=Candidate.objects.filter(day__runday__run=run,state='done').values('unp'))
        else: return rows.none()
    sorting={'name':'search_name','registration':'registered_on','added':'-admitted_at','oldest':'admitted_at'}
    return rows.order_by(sorting.get(request.GET.get('sort'),'-admitted_at'),'pk')

@allowed
def companies(request):
    from django.core.paginator import Paginator
    rows = Paginator(company_query(request),50).get_page(request.GET.get('page'))
    params=request.GET.copy()
    params.pop('page',None)
    from .forms import ActivityFilterForm
    from .progress import collection_progress
    from .presentation import list_context
    return render(request,'crm/list.html',{**list_context(request),'phone_results':PHONE_RESULTS,'activity_options':__import__('crm.models',fromlist=['Activity']).Activity.objects.filter(current=True).values('code','name').distinct().order_by('code')[:1000],'team':team(),'regions':Company.objects.exclude(region='').values_list('region',flat=True).distinct(),'states':Company.objects.exclude(egr_state='').values_list('egr_state',flat=True).distinct(),'progress':collection_progress(),'activity_form':ActivityFilterForm(request.GET),'rows':rows,'q':request.GET.get('q',''),'statuses':status_choices(),'query':params.urlencode(),'list_return_url':request.get_full_path()})

@allowed
def companies_export(request):
    import csv
    from django.http import HttpResponse
    from .forms import ActivityFilterForm
    if not ActivityFilterForm(request.GET).is_valid():
        return HttpResponse('Некорректный фильтр ОКЭД. Вернитесь к списку компаний и исправьте его.',status=400,content_type='text/plain; charset=utf-8')
    from .exports import export_rows
    return export_rows(request,company_query(request))

@owner_only
def search_egr(request):
    import re
    from .egr import Client, SourceError
    from .leases import acquire, release

    name = request.GET.get('name', '').strip()
    results, error = {}, ''
    if name and len(name) <= 150:
        lease = acquire()
        if not lease:
            error = 'Источник занят или приостановлен. Повторите после освобождения.'
        else:
            try:
                for record in Client(lease=lease).get('getShortInfoByRegName', name):
                    unp = str(record.get('ngrn', ''))
                    if not re.fullmatch(r'[0-9]{9}', unp):
                        continue
                    label = record.get('vnaim') or record.get('vfn') or record.get('vfio') or record.get('vn')
                    if isinstance(label, str):
                        results.setdefault(unp, set()).add(label)
            except SourceError as exc:
                error = str(exc)
            finally:
                release(lease)
    else:
        error = 'Введите название или его часть длиной до 150 символов.'
    return render(request, 'crm/egr_search.html', {
        'name': name, 'error': error,
        'results': [(unp, ' / '.join(sorted(labels))) for unp, labels in list(results.items())[:100]],
        'truncated': len(results) > 100,
    })


@owner_only
def imports(request):
    from datetime import timedelta
    import json
    from django.conf import settings
    from django.contrib import messages
    from .forms import LookupForm, PeriodForm, ScheduleForm
    from .models import ActiveSnapshot, CollectionJob, CollectorSettings, SourceControl
    from .jobs import enqueue_lookup, enqueue_day, enqueue_period, enqueue_snapshot
    config,_ = CollectorSettings.objects.get_or_create(pk=1)
    source,_ = SourceControl.objects.get_or_create(pk=1)
    yesterday = timezone.localdate()-timedelta(days=1)
    lookup = LookupForm(initial={'unp': request.GET.get('unp', '')})
    period = PeriodForm(initial={'start':yesterday,'end':yesterday})
    schedule = ScheduleForm(instance=config)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'snapshot_file':
            from .egr import SourceError
            from .leases import acquire, release
            from .state_snapshots import MAX_BYTES, apply_snapshot

            upload = request.FILES.get('snapshot')
            try:
                if not upload or upload.size > MAX_BYTES:
                    raise SourceError('Выберите JSON-файл снимка размером до 20 МБ.')
                observed_at = request.POST.get('observed_at')
                if observed_at:
                    from django.forms import DateTimeField
                    from django.core.exceptions import ValidationError
                    try:
                        observed_at = DateTimeField().clean(observed_at)
                    except ValidationError as exc:
                        raise SourceError('Укажите корректные дату и время снимка.') from exc
                    if observed_at > timezone.now():
                        raise SourceError('Время снимка не может быть в будущем.')
                records = json.load(upload)
                lease = acquire()
                if not lease:
                    raise SourceError('Источник занят или на паузе. Повторите после освобождения.')
                try:
                    snapshot = apply_snapshot(records, lease, observed_at)
                finally:
                    release(lease)
                messages.success(request, f'Снимок принят. Добавлено УНП: {snapshot.added_count}, выбыло: {snapshot.removed_count}.')
                return redirect('/imports/?tab=progress')
            except (SourceError, ValueError, UnicodeError) as exc:
                messages.error(request, f'Снимок отклонён: {exc}')
        elif action == 'snapshot_fetch':
            job = enqueue_snapshot(timezone.localdate(), manual=True)
            return redirect(f'/jobs/{job.pk}/')
        elif action in ('period', 'initialize') and not settings.EGR_LEGACY_PERIOD:
            messages.error(request, 'Сбор за период отключён. Импортируйте снимок действующих субъектов.')
        elif action == 'lookup':
            lookup = LookupForm(request.POST)
            if lookup.is_valid():
                job = enqueue_lookup(lookup.cleaned_data['unp'])
                return redirect(f'/jobs/{job.pk}/')
            messages.error(request,'Проверка УНП не запущена. '+' '.join(str(error) for errors in lookup.errors.values() for error in errors))
        elif action == 'period':
            period = PeriodForm(request.POST)
            if period.is_valid():
                enqueue_period(period.cleaned_data['start'],period.cleaned_data['end'],actor=request.user)
                messages.success(request,f'Период {period.cleaned_data["start"]:%d.%m.%Y}–{period.cleaned_data["end"]:%d.%m.%Y} принят в очередь. Сборщик обработает новые и незавершённые задания; завершённые дни повторно не загружаются. Прогресс ниже обновляется автоматически.')
                return redirect('/imports/?tab=progress')
            messages.error(request,' '.join(str(error) for errors in period.errors.values() for error in errors))
        elif action == 'fill_activities':
            count=0
            for unp in Company.objects.filter(activity_checked_at__isnull=True).values_list('unp',flat=True).iterator():
                enqueue_lookup(unp)
                count+=1
            messages.success(request,f'В очередь обновления поставлено компаний: {count}. Существующие заметки и статусы сохраняются.')
            return redirect('/imports/?tab=progress')
        elif action == 'initialize':
            enqueue_period(timezone.localdate()-timedelta(days=365),timezone.localdate()-timedelta(days=1),actor=request.user,title='Годовая загрузка')
            messages.success(request,'В очередь добавлены последние 365 завершённых дней. Уже завершённые дни не загружаются повторно.')
            return redirect('/imports/?tab=progress')
        elif action == 'schedule':
            schedule = ScheduleForm(request.POST,instance=config)
            if schedule.is_valid():
                schedule.save()
                messages.success(request,'Расписание сохранено. Оно выполняется только при работающем сборщике.')
                return redirect('/imports/?tab=progress')
            messages.error(request,'Расписание не сохранено. '+' '.join(str(error) for errors in schedule.errors.values() for error in errors))
        elif action in ('pause','resume'):
            if action == 'resume' and source.retry_after and source.retry_after > timezone.now():
                messages.error(request, 'Подождите до указанного ЕГР времени перед возобновлением.')
                return redirect('/imports/?tab=progress')
            source.paused = action == 'pause'
            if action == 'resume': source.reason = ''
            else: source.reason = 'Пауза включена пользователем'
            source.save(update_fields=['paused','reason'])
            messages.success(request,'Настройка источника сохранена. Текущий запрос может ещё завершаться.')
            return redirect('/imports/?tab=progress')
        elif action == 'retry':
            job = get_object_or_404(CollectionJob,pk=request.POST.get('job'))
            if job.period_unavailable:
                messages.error(request, 'Сбор по датам отключён. В разделе «Новый сбор / УНП» можно импортировать снимок или проверить УНП.')
                return redirect('/imports/?tab=progress')
            if job.can_retry:
                if job.day: enqueue_day(job.day.day)
                elif job.kind == 'unp': enqueue_lookup(job.unp)
                else:
                    job.state, job.message, job.attempts, job.retry_at = 'pending', '', 0, None
                    job.save(update_fields=['state','message','attempts','retry_at','updated_at'])
                messages.success(request,'Задание поставлено на повтор. Если источник на паузе, сначала устраните причину и возобновите его.')
            return redirect('/imports/?tab=progress')
    online = config.heartbeat and timezone.now()-config.heartbeat < timedelta(minutes=15)
    from .progress import collection_progress
    tab=request.GET.get('tab','start')
    if request.method=='POST' and request.POST.get('action')=='schedule': tab='schedule'
    snapshot = ActiveSnapshot.objects.defer('members').order_by('-observed_at', '-pk').first()
    return render(request,'crm/imports.html',{'snapshot':snapshot,
        'snapshot_overdue': snapshot and timezone.localdate(snapshot.observed_at) < yesterday,
        'live_snapshots':settings.EGR_LIVE_SNAPSHOTS,'legacy_period':settings.EGR_LEGACY_PERIOD,'tab':tab,'progress':collection_progress(),'jobs':CollectionJob.objects.select_related('company','day').order_by('-updated_at')[:50],'lookup':lookup,'period':period,'schedule':schedule,'source':source,'reset_paused':source.reason.startswith('Сбор сброшен'),'online':online,'heartbeat':config.heartbeat})

@allowed
def job_status(request,pk):
    from .models import CollectionJob
    return render(request,'crm/job.html',{'job':get_object_or_404(CollectionJob.objects.select_related('day', 'company').prefetch_related('history'),pk=pk)})

@allowed
def day_export(request,pk):
    import csv
    from django.http import HttpResponse
    day = get_object_or_404(ImportDay,pk=pk)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="egr-unp-{day.day.isoformat()}.csv"'
    response.write('\ufeff')
    writer = csv.writer(response,delimiter=';')
    writer.writerow(['УНП (текст)','Дата регистрации','Обработка','Включён в CRM'])
    admitted = set(Company.objects.filter(admitted_at__isnull=False,unp__in=day.candidates.values('unp')).values_list('unp',flat=True))
    for item in day.candidates.order_by('unp'):
        # Prefix text fields with apostrophe; no spreadsheet formulas.
        writer.writerow(["'"+item.unp,day.day.isoformat(),{'done':'Обработан','pending':'В очереди','error':'Ошибка','cancelled':'Отменено'}.get(item.state,item.state),'Да' if item.unp in admitted else 'Нет'])
    return response

@allowed
def statistics(request):
    from .dashboard import dashboard_context
    return render(request,'crm/statistics.html',dashboard_context(request.GET,request.user))

@allowed
def import_progress(request):
    from django.http import JsonResponse
    from .progress import collection_progress
    response=JsonResponse(collection_progress())
    response['Cache-Control']='no-store'
    return response

@owner_only
def reset_imports(request):
    from django.contrib import messages
    from .models import CollectionJob
    if request.method == 'POST':
        if request.POST.get('confirm') != 'reset':
            messages.error(request,'Подтвердите сброс на странице ниже.')
        else:
            from .collection_control import reset_collection
            count=reset_collection(request.user)
            messages.success(request,f'Сбор сброшен. Отменено заданий: {count}. Компании и ручные правки сохранены. Расписание выключено, источник на паузе. Для нового сбора выберите период и возобновите источник.')
            return redirect('/imports/')
    return render(request,'crm/reset.html',{'pending':CollectionJob.objects.filter(state__in=['pending','running','error']).count(),'companies':Company.objects.count()})

@allowed
def company_fragment(request):
    from django.core.paginator import Paginator
    params=request.GET.copy();params.pop('page',None)
    from .presentation import list_context
    query = request.GET.urlencode()
    return render(request, 'crm/company_fragment.html', {
        **list_context(request),
        'rows': Paginator(company_query(request), 50).get_page(request.GET.get('page')),
        'query': params.urlencode(), 'statuses': status_choices(),
        'list_return_url': '/?' + query if query else '/',
    })

@owner_only
def job_fragment(request):
    from .models import CollectionJob
    return render(request,'crm/job_table.html',{'jobs':CollectionJob.objects.select_related('day','company').order_by('-updated_at')[:50]})
