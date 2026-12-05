"""Explicit outreach decisions shared by list, card and bulk status changes."""
from django.core.exceptions import ValidationError
from django.utils import timezone
from .models import CompanyReview, WorkDay, Audit, Interaction


def record_decision(company,user,before):
    if before!='Новая' or company.status=='Новая' or company.admitted_at is None:return False
    from .reviewing import summary
    now=timezone.now();day=timezone.localdate(now)
    WorkDay.objects.get_or_create(user=user,day=day,defaults={'target':summary(user,day)['target']})
    results={'В работе':'in_work','Не подходит':'not_fit','Переговоры':'negotiation','Клиент':'client','Отказ':'refusal','Вернуться позже':'follow_up'}
    _,created=CompanyReview.objects.get_or_create(company=company,user=user,defaults={'result':results.get(company.status,'changed'),'note':f'Первичный разбор: {before} → {company.status}.','completed_at':now})
    return created


def change_status(company,user,status):
    before=company.status
    if before==status:return False
    if status=='В работе' and (company.do_not_contact or company.contacts.filter(do_not_contact=True).exists()):
        raise ValidationError('У компании или контакта установлен запрет обращений. Сначала проверьте его в карточке.')
    company.status=status
    fields=['status']
    if company.follow_up_on and status != 'Вернуться позже':
        company.follow_up_on = None
        fields.append('follow_up_on')
    if status=='В работе' and before=='Новая':
        company.reply_state='waiting';fields.append('reply_state')
        Interaction.objects.create(company=company,actor=user,kind='message',result='attempt',note='Первое сообщение отмечено отправленным: компания переведена в работу.')
    company.save(update_fields=fields)
    Audit.objects.create(company=company,actor=user,changes={'status':{'before':before,'after':status}})
    from django.core.cache import cache
    cache.delete('crm-nav-counts-v31')
    return record_decision(company,user,before)


def mark_reply(company,user,state,record_event=True):
    if state not in ('answered','no_reply'):
        raise ValidationError('Неизвестная отметка ответа.')
    set_reply_state(company, user, state, record_event)


def set_reply_state(company, user, state, record_event=False):
    if company.status!='В работе':raise ValidationError('Отметка ответа доступна для компаний в работе. Обновите список.')
    if company.reply_state==state:return
    before=company.reply_state;company.reply_state=state;company.save(update_fields=['reply_state'])
    label=company.get_reply_state_display()
    if record_event:
        Interaction.objects.create(company=company,actor=user,kind='reply' if state=='answered' else 'note',result='answered' if state=='answered' else 'other',note=f'Быстрая отметка: {label}.')
    Audit.objects.create(company=company,actor=user,changes={'reply_state':{'before':before,'after':state}})


def schedule_follow_up(company, user, day):
    change_status(company, user, 'Вернуться позже')
    if company.follow_up_on == day:
        return
    before = company.follow_up_on
    company.follow_up_on = day
    company.save(update_fields=['follow_up_on'])
    Audit.objects.create(company=company, actor=user, changes={
        'follow_up_on': {'before': before.isoformat() if before else '', 'after': day.isoformat()}
    })


OUTREACH_COLUMNS = {
    'working': ('В работе', ''),
    'waiting': ('В работе', 'waiting'),
    'answered': ('В работе', 'answered'),
    'later': ('Вернуться позже', None),
    'negotiation': ('Переговоры', None),
}
OUTREACH_STATUSES = frozenset(status for status, _ in OUTREACH_COLUMNS.values())


def move_outreach(company, user, column, follow_up_on):
    from django.forms import DateField
    from .business import status_choices

    if company.status not in OUTREACH_STATUSES or column not in OUTREACH_COLUMNS:
        raise ValidationError('Выберите доступный этап активного обращения.')
    status, reply = OUTREACH_COLUMNS[column]
    if status not in dict(status_choices()):
        raise ValidationError('Этот статус выключен в настройках.')
    if column == 'later':
        day = DateField(label='Дата возврата').clean(follow_up_on)
        if day < timezone.localdate():
            raise ValidationError('Выберите сегодняшнюю или будущую дату.')
        schedule_follow_up(company, user, day)
        return
    change_status(company, user, status)
    if reply is not None:
        set_reply_state(company, user, reply, record_event=reply == 'answered')


def log_outreach_channel(company, user, channel):
    if company.status not in OUTREACH_STATUSES or channel not in dict(Interaction.CHANNELS):
        raise ValidationError('Выберите канал для активного обращения.')
    if company.do_not_contact or company.contacts.filter(do_not_contact=True).exists():
        raise ValidationError('У компании или контакта установлен запрет обращений.')
    Interaction.objects.create(
        company=company, actor=user, kind='message', result='attempt',
        channel=channel, note='Отправку сообщения отметил пользователь.',
    )
    Audit.objects.create(company=company, actor=user, changes={
        'interaction': f'Отмечена отправка сообщения: {dict(Interaction.CHANNELS)[channel]}.'
    })


def set_outreach_priority(company, user, value):
    from django.forms import IntegerField

    if company.status not in ('Вернуться позже', 'Переговоры') and not (
        company.status == 'В работе' and company.reply_state == 'answered'
    ):
        raise ValidationError('Приоритет доступен для ответивших, переговоров и отложенных обращений.')
    priority = IntegerField(min_value=1, max_value=5, required=False).clean(value)
    before = company.outreach_priority
    if priority == before:
        return
    company.outreach_priority = priority
    company.save(update_fields=['outreach_priority'])
    Audit.objects.create(company=company, actor=user, changes={
        'outreach_priority': {'before': before, 'after': priority}
    })
