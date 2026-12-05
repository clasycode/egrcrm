import io,json,tempfile,zipfile,hashlib
from pathlib import Path
from django.test import TestCase,Client,override_settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from .models import Company,Contact,CompanyReview,Interaction,WorkDay,AccessProfile,CRMStatus
from .reviewing import summary

@override_settings(SECURE_SSL_REDIRECT=False,SESSION_COOKIE_SECURE=False)
class QuickLeadTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user('lead-manager')
        AccessProfile.objects.create(user=self.user,role='manager');self.client.force_login(self.user)
        self.row=Company.objects.create(unp='900123456',kind=1,name='ООО «Лид»',admitted_at=timezone.now(),notes='Старая заметка')
        Contact.objects.create(company=self.row,kind='phone',raw='+375298893777')
    def act(self,action,**extra):
        self.row.refresh_from_db()
        payload={'action':action,'previous_status':self.row.status,'previous_reply':self.row.reply_state,**extra}
        return self.client.post(f'/companies/{self.row.pk}/lead-action/',payload,HTTP_ACCEPT='application/json')
    def test_full_workflow_without_card_and_unique_daily_progress(self):
        response=self.act('start');self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['work']['done'],1);self.assertTrue(response.json()['counted'])
        self.row.refresh_from_db();self.assertEqual((self.row.status,self.row.reply_state),('В работе','waiting'))
        self.assertIsNone(self.row.viewed_at);self.assertEqual(self.row.notes,'Старая заметка')
        self.assertEqual(Interaction.objects.filter(kind='message').count(),1)
        self.assertEqual(self.act('no_reply').status_code,200)
        response=self.act('answered');self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['replies_today'],1)
        self.assertEqual(self.act('negotiation').status_code,200)
        self.assertEqual(self.act('client').status_code,200)
        self.row.refresh_from_db();self.assertEqual(self.row.status,'Клиент')
        self.assertEqual(summary(self.user)['done'],1);self.assertEqual(CompanyReview.objects.count(),1)
    def test_one_click_disqualification_no_message_or_required_note(self):
        self.assertEqual(self.act('not_fit').status_code,200)
        self.row.refresh_from_db();self.assertEqual(self.row.status,'Не подходит')
        self.assertEqual(CompanyReview.objects.get().result,'not_fit');self.assertFalse(Interaction.objects.exists())
    def test_existing_in_work_reply_does_not_count_as_new_lead(self):
        self.row.status='В работе';self.row.save(update_fields=['status'])
        self.assertEqual(self.act('answered').status_code,200)
        self.assertEqual(summary(self.user)['done'],0)
        self.assertEqual(self.act('refusal').status_code,200)
        self.assertEqual(summary(self.user)['done'],0)
    def test_stale_repeated_click_and_response_change_conflict(self):
        self.assertEqual(self.act('start').status_code,200)
        self.assertEqual(self.act('start',previous_status='Новая').status_code,409)
        self.assertEqual(self.act('answered').status_code,200)
        self.assertEqual(self.act('no_reply',previous_reply='waiting').status_code,409)
        self.assertEqual(Interaction.objects.filter(kind='message').count(),1)
    def test_transition_in_list_card_and_bulk_all_count(self):
        for index,route in enumerate(('status','card','bulk')):
            row=Company.objects.create(unp=f'90000000{index}',kind=1,admitted_at=timezone.now())
            if route=='status':response=self.client.post(f'/companies/{row.pk}/status/',{'status':'В работе','previous_status':'Новая'},HTTP_ACCEPT='application/json')
            elif route=='card':response=self.client.post(f'/companies/{row.pk}/',{'status':'В работе','notes':'Сохранена'})
            else:response=self.client.post('/bulk/',{'selected':[row.pk],'action':'status','status':'В работе'})
            self.assertIn(response.status_code,(200,302))
        self.assertEqual(summary(self.user)['done'],3)
        self.assertEqual(Interaction.objects.filter(kind='message').count(),3)
        self.assertEqual(WorkDay.objects.get().target,15)
    def test_disabled_stage_contact_ban_invalid_state_and_private_routes(self):
        self.assertEqual(self.act('answered').status_code,400)
        self.row.do_not_contact=True;self.row.save(update_fields=['do_not_contact'])
        self.assertEqual(self.act('start').status_code,400)
        self.assertEqual(self.act('not_fit').status_code,200)
        row=Company.objects.create(unp='900444444',kind=1,admitted_at=timezone.now())
        CRMStatus.objects.filter(name='В работе').update(active=False)
        self.assertEqual(self.client.post(f'/companies/{row.pk}/lead-action/',{'action':'start','previous_status':'Новая','previous_reply':''},HTTP_ACCEPT='application/json').status_code,400)
        self.assertEqual(self.client.get(f'/companies/{row.pk}/lead-action/').status_code,405)
        csrf=Client(enforce_csrf_checks=True);csrf.force_login(self.user)
        self.assertEqual(csrf.post(f'/companies/{row.pk}/lead-action/',{}).status_code,403)
        self.client.logout();self.assertEqual(self.act('start').status_code,302)
    def test_tabs_show_current_state_not_card_views(self):
        self.row.viewed_at=timezone.now();self.row.save(update_fields=['viewed_at'])
        self.assertContains(self.client.get('/work/'),'data-company-id="'+str(self.row.pk)+'"')
        self.act('start');self.assertNotContains(self.client.get('/work/'),'data-company-id="'+str(self.row.pk)+'"')
        self.assertContains(self.client.get('/work/?tab=working'),'data-company-id="'+str(self.row.pk)+'"')
        self.act('answered');self.assertContains(self.client.get('/work/?tab=answered'),'data-company-id="'+str(self.row.pk)+'"')
        self.assertNotContains(self.client.get('/work/?tab=no_reply'),'data-company-id="'+str(self.row.pk)+'"')
    def test_old_review_is_preserved_not_recounted(self):
        review=CompanyReview.objects.create(company=self.row,user=self.user,result='ready',note='Прежний итог')
        old=review.completed_at
        response=self.act('start');self.assertFalse(response.json()['counted'])
        review.refresh_from_db();self.assertEqual((review.result,review.note,review.completed_at),('ready','Прежний итог',old))
    def test_old_zip_without_new_field_and_new_reply_round_trip(self):
        from .backups import create_archive,restore_archive
        with tempfile.TemporaryDirectory() as directory,override_settings(BACKUP_DIR=Path(directory)):
            self.act('start');self.act('answered')
            record=create_archive();file=Path(directory)/record.filename
            raw=file.read_bytes()
            restore_archive(io.BytesIO(raw),self.user,replace=True)
            self.row.refresh_from_db();self.assertEqual(self.row.reply_state,'answered')
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                manifest=json.loads(archive.read('manifest.json'));records=json.loads(archive.read('data.json'))
            for item in records:
                if item['model']=='crm.company':item['fields'].pop('reply_state',None)
            payload=json.dumps(records,ensure_ascii=False).encode()
            manifest['sha256']=hashlib.sha256(payload).hexdigest()
            manifest['migrations']=[name for name in manifest['migrations'] if not name.startswith('0017')]
            old=io.BytesIO()
            with zipfile.ZipFile(old,'w') as archive:archive.writestr('manifest.json',json.dumps(manifest));archive.writestr('data.json',payload)
            old.seek(0);restore_archive(old,self.user,replace=True)
            self.row.refresh_from_db();self.assertEqual(self.row.reply_state,'');self.assertEqual(self.row.notes,'Старая заметка')
    def test_new_filter_tracks_status_not_opening_the_card(self):
        self.client.get(f'/companies/{self.row.pk}/')
        self.assertContains(self.client.get('/?new=1'),'data-company-id="'+str(self.row.pk)+'"')
        self.act('not_fit')
        self.assertNotContains(self.client.get('/?new=1'),'data-company-id="'+str(self.row.pk)+'"')
    def test_saved_reply_in_card_agrees_with_fast_processing(self):
        self.act('start')
        self.client.post(f'/companies/{self.row.pk}/',{'action':'interaction','kind':'reply','result':'answered','note':'Получен ответ','occurred_at':timezone.localtime().strftime('%Y-%m-%dT%H:%M')})
        self.row.refresh_from_db();self.assertEqual(self.row.reply_state,'answered')
        self.assertEqual(Interaction.objects.filter(company=self.row,kind='reply').count(),1)
        self.assertEqual(summary(self.user)['done'],1)


@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class OutreachBoardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('outreach-owner', is_staff=True)
        self.client.force_login(self.user)
        self.company = Company.objects.create(
            unp='900123457', name='Компания для возврата', kind=1, admitted_at=timezone.now(),
            status='В работе', reply_state='answered',
        )

    def act(self, action, **fields):
        self.company.refresh_from_db()
        return self.client.post(f'/companies/{self.company.pk}/lead-action/', {
            'action': action, 'next': '/outreach/', 'previous_status': self.company.status,
            'previous_reply': self.company.reply_state, **fields,
        })

    def test_follow_up_is_due_and_closing_it_preserves_reply_history(self):
        self.assertRedirects(self.act('follow_up', follow_up_on=timezone.localdate().isoformat()), '/outreach/')
        self.company.refresh_from_db()
        self.assertEqual(self.company.follow_up_on, timezone.localdate())
        self.assertContains(self.client.get('/outreach/?due=1'), self.company.name)
        self.assertContains(self.client.get('/work/'), 'Пора вернуться к обращению')
        self.assertRedirects(self.act('negotiation'), '/outreach/')
        self.company.refresh_from_db()
        self.assertIsNone(self.company.follow_up_on)
        self.assertEqual((self.company.status, self.company.reply_state), ('Переговоры', 'answered'))
        self.assertNotContains(self.client.get('/outreach/?due=1'), self.company.name)
        self.assertFalse(CompanyReview.objects.exists())

    def test_filtered_return_url_is_preserved_through_card_write(self):
        list_path = '/?q=900123457&kind=1&page=2'
        card = f'/companies/{self.company.pk}/'
        self.assertEqual(self.client.get(card, {'back': list_path}).context['back_url'], list_path)
        self.assertEqual(self.client.get(card, {'back': '//example.org'}).context['back_url'], '/')
        self.assertContains(self.client.get('/companies/fragment/?q=900123457'), '?back=')
        from urllib.parse import urlencode
        url = card + '?' + urlencode({'back': list_path})
        response = self.client.post(url, {'action': 'save', 'notes': 'Оставить фильтр'})
        self.assertRedirects(response, url, fetch_redirect_response=False)

    def test_board_move_and_manual_channel_are_separate(self):
        from datetime import timedelta
        from .models import Task

        Contact.objects.create(company=self.company, kind='phone', raw='+375291234567')
        Task.objects.create(company=self.company, title='Сверить предложение', due_at=timezone.now())
        board = self.client.get('/outreach/')
        self.assertContains(board, 'В работе')
        self.assertContains(board, 'https://t.me/+375291234567')
        self.assertContains(board, 'Сверить предложение')
        self.assertFalse(Interaction.objects.exists())
        self.assertRedirects(self.act('record_channel', channel='telegram'), '/outreach/')
        self.assertEqual(Interaction.objects.get().channel, 'telegram')
        future = timezone.localdate() + timedelta(days=1)
        self.assertRedirects(self.act('board_move', column='later', follow_up_on=future.isoformat()), '/outreach/')
        self.company.refresh_from_db()
        self.assertEqual((self.company.status, self.company.follow_up_on), ('Вернуться позже', future))
        self.assertRedirects(self.act('board_move', column='working'), '/outreach/')
        self.company.refresh_from_db()
        self.assertEqual((self.company.status, self.company.reply_state), ('В работе', ''))
        self.assertEqual(Interaction.objects.count(), 1)

    def test_board_quick_refusal_returns_status_without_rendering_metrics(self):
        from unittest.mock import patch

        with patch('crm.work_views.live_metrics', side_effect=AssertionError('unexpected dashboard render')):
            response = self.client.post(f'/companies/{self.company.pk}/lead-action/', {
                'action': 'refusal', 'previous_status': self.company.status,
                'previous_reply': self.company.reply_state,
            }, HTTP_ACCEPT='application/json', HTTP_X_OUTREACH_BOARD='1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'Отказ')
        self.assertNotContains(self.client.get('/outreach/'), self.company.name)

    def test_scoped_search_and_priority_only_change_the_chosen_column(self):
        other = Company.objects.create(
            unp='900123458', name='Другой ответ', kind=1, admitted_at=timezone.now(),
            status='В работе', reply_state='answered', outreach_priority=2,
        )
        response = self.client.post(f'/companies/{self.company.pk}/lead-action/', {
            'action': 'set_priority', 'priority': 4, 'previous_status': self.company.status,
            'previous_reply': self.company.reply_state,
        }, HTTP_ACCEPT='application/json', HTTP_X_OUTREACH_BOARD='1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['priority'], 4)
        filtered = self.client.get('/outreach/', {'column': 'working', 'column_q': '900123457'})
        self.assertContains(filtered, self.company.name)
        self.assertNotContains(filtered, other.name)
        ordered = self.client.get('/outreach/', {'column': 'working', 'column_sort': 'priority'})
        self.assertEqual([row.pk for row in ordered.context['column']['cards']], [self.company.pk, other.pk])

    def test_scoped_close_requires_current_confirmation_and_is_reversible(self):
        waiting = []
        for number in range(25):
            waiting.append(Company.objects.create(
                unp=str(100000000 + number), name='Пачка', kind=1, admitted_at=timezone.now(),
                status='В работе', reply_state='waiting',
            ))
        untouched = Company.objects.create(
            unp='900123459', name='Другой список', kind=1, admitted_at=timezone.now(),
            status='В работе', reply_state='waiting',
        )
        fields = {'column_q': 'Пачка'}
        preview = self.client.get('/outreach/close/', fields)
        self.assertEqual(preview.context['count'], 25)
        waiting[0].status = 'Переговоры'
        waiting[0].save(update_fields=['status'])
        stale = self.client.post('/outreach/close/', {**fields, 'token': preview.context['token']})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(Company.objects.filter(outreach_closed_at__isnull=False).count(), 0)
        self.assertRedirects(self.client.post('/outreach/close/', {
            **fields, 'token': stale.context['token'],
        }), '/outreach/closed/')
        self.assertEqual(Company.objects.filter(outreach_closed_at__isnull=False).count(), 24)
        untouched.refresh_from_db()
        self.assertIsNone(untouched.outreach_closed_at)
        closed = self.client.get('/outreach/closed/')
        self.assertEqual(closed.context['latest_count'], 24)
        self.assertRedirects(self.client.post('/outreach/closed/', {
            'batch': closed.context['latest_batch'],
        }), '/outreach/closed/')
        self.assertEqual(Company.objects.filter(outreach_closed_at__isnull=False).count(), 0)
        waiting[1].refresh_from_db()
        self.assertEqual(waiting[1].reply_state, 'waiting')
        self.assertFalse(Interaction.objects.exists())

    def test_analytics_counts_late_outcome_from_audit_and_first_sends_once(self):
        from datetime import timedelta
        from .models import Audit

        now = timezone.now()
        first = now - timedelta(days=8)
        for when in (first, first + timedelta(minutes=5)):
            Interaction.objects.create(company=self.company, kind='message', result='attempt', occurred_at=when)
        self.company.status = 'Клиент'
        self.company.save(update_fields=['status'])
        Audit.objects.create(company=self.company, changes={'status': {'before': 'Переговоры', 'after': 'Клиент'}})
        day = timezone.localdate(first)
        response = self.client.get('/outreach/analytics/', {
            'start': day.isoformat(), 'end': day.isoformat(), 'metric': 'client',
        })
        self.assertEqual(response.status_code, 200)
        metrics = {metric['key']: metric['total'] for metric in response.context['metrics']}
        self.assertEqual((metrics['contacted'], metrics['client'], metrics['answered']), (1, 1, 0))
        self.assertEqual(response.context['activity_count'], 2)
        self.assertContains(response, self.company.name)

    def test_outreach_payment_attribution_and_duplicate_submission(self):
        from datetime import timedelta
        from decimal import Decimal
        from uuid import uuid4

        from .models import OutreachPayment

        today = timezone.localdate()
        first = timezone.now() - timedelta(days=8)
        Interaction.objects.create(company=self.company, kind='message', result='attempt', occurred_at=first)
        deal = f'/companies/{self.company.pk}/outreach-deal/'
        self.assertRedirects(self.client.post(deal, {
            'action': 'save_deal', 'agreed_amount': '500', 'currency': 'BYN', 'campaign': 'Выборка А',
        }), deal)
        payload = {'action': 'add_payment', 'entry_id': str(uuid4()), 'paid_on': today.isoformat(), 'amount': '200'}
        for _ in range(2):
            self.assertRedirects(self.client.post(deal, payload), deal)
        self.assertEqual(OutreachPayment.objects.count(), 1)
        self.assertContains(self.client.get(deal), 'Оплачено частично')
        first_day = timezone.localdate(first).isoformat()
        report = self.client.get('/outreach/analytics/', {'start': first_day, 'end': first_day})
        self.assertEqual(report.context['cohort_money'][0]['paid'], Decimal('200'))
        self.assertEqual(report.context['cohort_money'][0]['outstanding'], Decimal('300'))
        self.assertEqual(report.context['payment_totals'], [])
        self.assertEqual(report.context['campaign_comparison'][0]['key'], 'Выборка А')
        report = self.client.get('/outreach/analytics/', {'start': today.isoformat(), 'end': today.isoformat()})
        self.assertEqual(report.context['cohort_money'], [])
        self.assertEqual(report.context['payment_totals'][0]['amount'], Decimal('200'))
