from datetime import timedelta
from django.shortcuts import render,redirect,get_object_or_404
from django.http import HttpResponse,HttpResponseNotAllowed
from django.contrib import messages
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from .access import allowed
from .models import Company,CompanyReview,WorkDay,WorkPreference
from .reviewing import GoalForm,ReviewForm,summary,report

def work_context(user,goal=None,review=None,tab="new",q="",page=1):
    from django.core.paginator import Paginator
    from django.db.models import Q
    stats=summary(user)
    reviews=CompanyReview.objects.filter(user=user)
    companies=Company.objects.filter(admitted_at__isnull=False, outreach_closed_at__isnull=True).select_related('owner').prefetch_related('contacts','activities')
    tabs=[('new','Новые',companies.filter(status='Новая')),('working','В работе',companies.filter(status='В работе')),('answered','Ответили',companies.filter(status='В работе',reply_state='answered')),('no_reply','Не ответили',companies.filter(status='В работе',reply_state='no_reply')),('negotiation','Переговоры',companies.filter(status='Переговоры'))]
    selected=tab if tab in [item[0] for item in tabs] else 'new'
    choices=[{'key':key,'label':label,'count':rows.count()} for key,label,rows in tabs]
    rows=next(rows for key,label,rows in tabs if key==selected)
    if q:rows=rows.filter(Q(search_name__contains=q.casefold())|Q(unp__icontains=q))
    queue=Paginator(rows.order_by('-admitted_at','pk'),20).get_page(page)
    from .models import Interaction
    today=timezone.localdate()
    due = companies.filter(status='Вернуться позже', follow_up_on__lte=today).order_by('follow_up_on', 'pk')
    return {'follow_ups_due':due[:5],'follow_ups_due_count':due.count(),'work':stats,'goal_form':goal if goal is not None else GoalForm(initial={'target':stats['target']}),'review_form':review if review is not None else ReviewForm(),'queue':queue,'lead_tabs':choices,'lead_tab':selected,'q':q,'work_report':report(user,today-timedelta(days=13),today),'today_reviews':reviews.filter(completed_at__date=today).select_related('company').order_by('-completed_at'),'outreach_today':Interaction.objects.filter(actor=user,kind='message',occurred_at__date=today).values('company_id').distinct().count(),'replies_today':Interaction.objects.filter(actor=user,kind='reply',occurred_at__date=today).values('company_id').distinct().count()}

@allowed
def workday(request):
    goal=GoalForm(request.POST) if request.method=='POST' else None
    if goal is not None and goal.is_valid():
        WorkPreference.objects.update_or_create(user=request.user,defaults={'daily_target':goal.cleaned_data['target']})
        WorkDay.objects.update_or_create(user=request.user,day=timezone.localdate(),defaults={'target':goal.cleaned_data['target']})
        messages.success(request,'Цель сохранена на сегодня и для следующих дней. Прошлые дни не изменены.')
        return redirect('/work/')
    return render(request,'crm/workday.html',work_context(request.user,goal=goal,tab=request.GET.get('tab'),q=request.GET.get('q','').strip(),page=request.GET.get('page')))


@allowed
def outreach_board(request):
    from django.db.models import F, OuterRef, Prefetch, Q, Subquery
    from .models import Contact, Interaction, Task

    today = timezone.localdate()
    recent = Interaction.objects.filter(
        company=OuterRef('pk'), kind__in=('call', 'message'),
    ).order_by('-occurred_at', '-pk')
    companies = Company.objects.filter(admitted_at__isnull=False, outreach_closed_at__isnull=True).annotate(
        last_outreach=Subquery(recent.values('occurred_at')[:1]),
        last_channel=Subquery(recent.values('channel')[:1]),
    ).prefetch_related(Prefetch(
        'contacts', queryset=Contact.objects.filter(current=True, kind__in=('phone', 'email'), do_not_contact=False)
        .order_by('-kind', 'pk')[:3], to_attr='board_contacts',
    ), Prefetch('tasks', queryset=Task.objects.filter(completed_at__isnull=True)
                .order_by('due_at', 'pk')[:3], to_attr='board_tasks'))
    q = request.GET.get('q', '').strip()
    if q:
        companies = companies.filter(Q(search_name__contains=q.casefold()) | Q(unp__icontains=q))
    follow_up = companies.filter(status='Вернуться позже')
    due = follow_up.filter(follow_up_on__lte=today)
    stages = [
        ('waiting', 'Ждём ответа', companies.filter(status='В работе', reply_state='waiting')),
        ('later', 'Вернуться позже', follow_up),
        ('negotiation', 'Переговоры', companies.filter(status='Переговоры')),
        ('working', 'В работе', companies.filter(status='В работе', reply_state__in=('', 'answered'))),
    ]
    if request.GET.get('due') == '1':
        stages = [('later', 'Сегодня и просрочено', due)]
    partial = request.GET.get('column')
    local_q = request.GET.get('column_q', '').strip()[:150] if partial else ''
    sort = request.GET.get('column_sort', 'default') if partial else 'default'
    if sort not in ('default', 'priority', 'recent'):
        sort = 'default'
    try:
        limit = max(24, int(request.GET.get('limit', 24))) if partial else 24
    except ValueError:
        limit = 24
    columns = []
    for key, label, rows in stages:
        if partial and key != partial:
            continue
        if local_q:
            rows = rows.filter(Q(search_name__contains=local_q.casefold()) | Q(unp__icontains=local_q))
        recent_order = (F('last_outreach').desc(nulls_last=True), '-pk')
        order = (F('follow_up_on').asc(nulls_last=True), *recent_order) if key == 'later' and sort == 'default' else recent_order
        priority_sort = sort == 'priority' or (sort == 'default' and request.GET.get('due') == '1')
        if priority_sort:
            order = (F('outreach_priority').desc(nulls_last=True), *order)
        cards = list(rows.order_by(*order)[:limit])
        for card in cards:
            if key == 'waiting' and card.last_outreach:
                card.wait_days = max(0, (today - timezone.localdate(card.last_outreach)).days)
        columns.append({
            'key': key, 'label': label, 'cards': cards,
            'count': rows.count(), 'limit': limit, 'search': local_q, 'sort': sort,
        })
    context = {
        'columns': columns, 'q': q, 'today': today, 'due_count': due.count(),
        'channel_choices': Interaction.CHANNELS,
        'priority_values': range(1, 6),
        'tomorrow': today + timedelta(days=1),
        'in_three_days': today + timedelta(days=3),
        'next_monday': today + timedelta(days=7 - today.weekday()),
        'board_url': request.get_full_path(),
    }
    if partial and columns:
        params = request.GET.copy()
        params.pop('column', None)
        params.pop('limit', None)
        params.pop('column_q', None)
        params.pop('column_sort', None)
        context.update(column=columns[0], board_url=request.path + ('?' + params.urlencode() if params else ''))
        return render(request, 'crm/outreach_column.html', context)
    return render(request, 'crm/outreach_board.html', context)

@allowed
def complete(request):
    if request.method!='POST':return HttpResponseNotAllowed(['POST'])
    form=ReviewForm(request.POST)
    if form.is_valid():
        row=get_object_or_404(Company,pk=form.cleaned_data['company'],admitted_at__isnull=False)
        moment=timezone.now()
        today=timezone.localdate(moment)
        stats=summary(request.user,today)
        WorkDay.objects.get_or_create(user=request.user,day=today,defaults={'target':stats['target']})
        review,created=CompanyReview.objects.get_or_create(company=row,user=request.user,defaults={'result':form.cleaned_data['result'],'note':form.cleaned_data['note'],'completed_at':moment})
        if created:
            if row.viewed_at is None:
                row.viewed_at=moment;row.save(update_fields=['viewed_at'])
                from django.core.cache import cache
                cache.delete('crm-nav-counts-v31')
            from .work import log
            log(row,request.user,review=f'Обработка завершена: {review.get_result_display()}. {review.note}')
            messages.success(request,'Обработка сохранена. Компания засчитана в ваш дневной план.')
        else:messages.info(request,'Эта компания уже обработана вами. Повторно в план не засчитана; исходный итог сохранён.')
    else:
        messages.error(request,'Обработка не засчитана. Исправьте поля; ваш текст сохранён в форме.')
        return render(request,'crm/workday.html',work_context(request.user,review=form),status=400)
    target=request.POST.get('next','/work/')
    if not url_has_allowed_host_and_scheme(target,{request.get_host()},require_https=request.is_secure()):target='/work/'
    return redirect(target)

@allowed
def copy_company(request,pk):
    if request.method!='GET':return HttpResponseNotAllowed(['GET'])
    from .company_copy import company_brief
    row=get_object_or_404(Company.objects.select_related('owner').prefetch_related('contacts','activities'),pk=pk)
    response=HttpResponse(company_brief(row),content_type='text/plain; charset=utf-8')
    response['Cache-Control']='no-store'
    return response

@allowed
def lead_action(request,pk):
    from django.core.exceptions import ValidationError
    from django.http import JsonResponse
    from django.template.loader import render_to_string
    from .lead_actions import change_status,mark_reply,schedule_follow_up,move_outreach,log_outreach_channel,set_outreach_priority
    from .business import status_choices
    if request.method!='POST':return HttpResponseNotAllowed(['POST'])
    row=get_object_or_404(Company.objects.select_for_update(),pk=pk,admitted_at__isnull=False)
    action=request.POST.get('action')
    targets={'start':'В работе','not_fit':'Не подходит','negotiation':'Переговоры','client':'Клиент','refusal':'Отказ','resume':'В работе','follow_up':'Вернуться позже'}
    wants_json=request.headers.get('Accept')=='application/json'
    error='';code=400
    if request.POST.get('previous_status')!=row.status or request.POST.get('previous_reply')!=row.reply_state:
        error='Компания уже изменена. Обновите список, чтобы увидеть актуальный статус.';code=409
    elif action not in targets and action not in ('answered','no_reply','board_move','record_channel','set_priority'):error='Неизвестное действие.'
    elif action in targets and targets[action] not in dict(status_choices()):error='Этот статус выключен в настройках.'
    elif action=='start' and row.status!='Новая':error='Первое сообщение можно отметить только для новой компании.'
    elif action=='negotiation' and row.status not in ('В работе','Вернуться позже'):error='Сначала переведите компанию в работу.'
    elif action in ('client','refusal') and row.status not in ('В работе','Переговоры','Вернуться позже'):error='Сначала переведите компанию в работу.'
    elif action == 'resume' and row.status != 'Вернуться позже':
        error = 'Эта компания не отложена.'
    elif action == 'follow_up' and row.status not in ('В работе', 'Переговоры', 'Вернуться позже'):
        error = 'Назначить дату можно для активного обращения.'
    counted=False
    if not error:
        try:
            if action == 'board_move':
                move_outreach(row, request.user, request.POST.get('column'), request.POST.get('follow_up_on'))
            elif action == 'set_priority':
                set_outreach_priority(row, request.user, request.POST.get('priority'))
            elif action == 'record_channel':
                log_outreach_channel(row, request.user, request.POST.get('channel'))
            elif action == 'follow_up':
                from django.forms import DateField
                day = DateField().clean(request.POST.get('follow_up_on'))
                if day < timezone.localdate():
                    raise ValidationError('Выберите сегодняшнюю или будущую дату.')
                schedule_follow_up(row, request.user, day)
            elif action in targets:counted=change_status(row,request.user,targets[action])
            else:mark_reply(row,request.user,action)
        except ValidationError as exc:error=' '.join(exc.messages)
    if error:
        if wants_json:return JsonResponse({'error':error},status=code)
        messages.error(request,error)
    else:
        if wants_json and request.headers.get('X-Outreach-Board') == '1':
            from .models import Interaction

            latest = row.interactions.filter(kind__in=('call', 'message')).order_by('-occurred_at', '-pk').first()
            return JsonResponse({
                'status': row.status, 'reply_state': row.reply_state,
                'deal_url': f'/companies/{row.pk}/outreach-deal/' if action == 'client' else '',
                'priority': row.outreach_priority,
                'follow_up_on': row.follow_up_on,
                'last_outreach': timezone.localtime(latest.occurred_at).strftime('%d.%m.%Y %H:%M') if latest else '',
                'channel': latest.get_channel_display() if latest else '',
                'wait_days': max(0, (timezone.localdate() - timezone.localdate(latest.occurred_at)).days) if latest else None,
            })
        if wants_json:
            from .templatetags.ui import stage_badge
            return JsonResponse({'status':row.status,'reply_state':row.reply_state,'actions':render_to_string('crm/components/lead_actions.html',{'row':row},request=request),'badge':render_to_string('crm/components/status.html',stage_badge(row.status)),**live_metrics(request.user),'counted':counted,'work':summary(request.user),'clients':Company.objects.filter(admitted_at__isnull=False,status='Клиент').count()})
        messages.success(request,'Сохранено. '+('Компания засчитана в дневной план.' if counted else ''))
    target=request.POST.get('next','/work/')
    if not url_has_allowed_host_and_scheme(target,{request.get_host()},require_https=request.is_secure()):target='/work/'
    return redirect(target)


def live_metrics(user):
    from .models import Interaction
    today=timezone.localdate()
    rows=Company.objects.filter(admitted_at__isnull=False)
    from django.template.loader import render_to_string
    today_html=render_to_string('crm/components/today_decisions.html',{'today_reviews':CompanyReview.objects.filter(user=user,completed_at__date=today).select_related('company').order_by('-completed_at')})
    history=report(user,today-timedelta(days=13),today)
    history_html=render_to_string('crm/components/work_history.html',{'processing':history})
    return {'history_total':history['total'],'history_met_days':history['met_days'],'history_html':history_html,'today_html':today_html,'lead_counts':{'new':rows.filter(status='Новая').count(),'working':rows.filter(status='В работе').count(),'answered':rows.filter(status='В работе',reply_state='answered').count(),'no_reply':rows.filter(status='В работе',reply_state='no_reply').count(),'negotiation':rows.filter(status='Переговоры').count()},'outreach_today':Interaction.objects.filter(actor=user,kind='message',occurred_at__date=today).values('company_id').distinct().count(),'replies_today':Interaction.objects.filter(actor=user,kind='reply',occurred_at__date=today).values('company_id').distinct().count()}
