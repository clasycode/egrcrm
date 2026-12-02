from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .egr import Client, EndpointUnavailable, InvalidResponse, SourcePaused, TransientError
from .importer import enrich, local_date
from .company_data import registry_profile
from .models import CollectionJob, SourceControl


class EGRTransportTests(TestCase):
    @patch('crm.egr.time.sleep')
    @patch('crm.egr.urlopen')
    def test_name_is_encoded_once_and_by_period_is_disabled(self, open_url, _):
        response = open_url.return_value.__enter__.return_value
        response.status, response.read.return_value = 200, b'[]'
        response.headers = {}
        Client().get('getShortInfoByRegName', 'Тест % /')
        self.assertTrue(open_url.call_args.args[0].full_url.endswith('%D0%A2%D0%B5%D1%81%D1%82%20%25%20%2F'))
        with self.assertRaises(EndpointUnavailable):
            Client().get('getBaseInfoByPeriod', '01.11.2026', '01.11.2026')
        self.assertEqual(open_url.call_count, 1)

    @patch('crm.egr.time.sleep')
    @patch('crm.egr.urlopen')
    def test_snapshot_transport_rejects_malformed_and_truncated_bodies(self, open_url, _):
        response = open_url.return_value.__enter__.return_value
        response.status = 200
        for body, headers in ((b'<html/>', {}), (b'[{', {}), (b'[]', {'Content-Length': '9'})):
            response.read.return_value, response.headers = body, headers
            with self.assertRaises(InvalidResponse):
                Client().get('getRegNumByState', 1)

    @patch('crm.egr.time.sleep')
    @patch('crm.egr.urlopen')
    def test_network_retry_and_restriction(self, open_url, _):
        open_url.side_effect = URLError('test DNS')
        with self.assertRaises(TransientError):
            Client().get('getBaseInfoByRegNum', '100000001')
        self.assertEqual(open_url.call_count, 3)
        open_url.reset_mock()
        open_url.side_effect = HTTPError('', 429, '', {'Retry-After': '120'}, BytesIO())
        with self.assertRaises(SourcePaused):
            Client().get('getBaseInfoByRegNum', '100000001')
        self.assertEqual(open_url.call_count, 1)
        self.assertIsNotNone(SourceControl.objects.get(pk=1).retry_after)

    @patch('crm.egr.time.sleep')
    @patch('crm.egr.urlopen')
    def test_not_found_and_wrong_unp_do_not_mean_no_data(self, open_url, _):
        open_url.side_effect = HTTPError('', 404, '', {}, BytesIO())
        with self.assertRaises(EndpointUnavailable):
            Client().get('getAddressByRegNum', '100000001')
        self.assertEqual(open_url.call_count, 1)
        open_url.side_effect = None
        response = open_url.return_value.__enter__.return_value
        response.status, response.read.return_value = 200, b'[{"ngrn":100000002}]'
        response.headers = {}
        with self.assertRaises(InvalidResponse):
            Client().get('getBaseInfoByRegNum', '100000001')


@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class EGRProfileTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('registry-owner', is_staff=True))

    @patch('crm.egr.Client.get')
    def test_name_search_is_explicit_and_keeps_distinct_unps(self, get):
        self.assertContains(self.client.get('/imports/search/?name=%20'), 'Введите название')
        get.assert_not_called()
        get.return_value = [
            {'ngrn': 100000001, 'vnaim': 'Тест №1'},
            {'ngrn': 100000002, 'vnaim': 'Тест №2'},
        ]
        response = self.client.get('/imports/search/', {'name': 'Тест'})
        for value in ('Тест №1', 'Тест №2', 'могут быть неполными'):
            self.assertContains(response, value)
        get.assert_called_once_with('getShortInfoByRegName', 'Тест')
        self.assertFalse(CollectionJob.objects.exists())
        self.client.post('/imports/', {'action': 'lookup', 'unp': '100000002'})
        self.assertEqual(CollectionJob.objects.get().unp, '100000002')

    def test_current_contacts_history_and_failed_refresh_are_independent(self):
        unp = '100000001'

        def get(method, _):
            methods = {
                'getBaseInfoByRegNum': [{'nsi00211': {'nvob': 1}, 'dfrom': '1994-10-29T22:00:00Z'}],
                'getShortInfoByRegNum': [{'vnaim': 'Пример'}],
                'getAddressByRegNum': [
                    {'cact': '-', 'vtels': '123'},
                    {'cact': '+', 'vtels': '+375291234567; 456', 'vemail': 'Example@EXAMPLE.ORG',
                     'vfax': '+375171234567', 'vsite': 'example.org'},
                ],
                'getVEDByRegNum': [{'nsi00114': {'vkvdn': '00000', 'vnvdnp': 'Сведения отсутствуют'}}],
                'getAllJurNamesByRegNum': [{'vnaim': 'Старое название', 'vnaimb': 'Старая назва'}],
                'getEventByRegNum': [{'ngr04004': 123456789012, 'dto': '2026-03-04',
                                      'nsi00223': {'nkop': 21700, 'vnop': 'Уведомление о назначении (замене) руководителя'}}],
            }
            return [{'ngrn': unp, **record} for record in methods[method]]

        with patch('crm.egr.Client.get', side_effect=get):
            row = enrich(Client(), unp, include_history=True)
        self.assertEqual(row.kind, 1)
        self.assertEqual(str(row.registered_on), '1994-10-30')
        self.assertIsNone(local_date('2026-11'))
        self.assertFalse(row.activities.exists())
        self.assertFalse(row.contacts.filter(raw='123').exists())
        self.assertEqual(row.contacts.get(kind='fax').normalized, '+375171234567')
        self.assertEqual(row.contacts.get(kind='email').normalized, 'Example@example.org')
        event = registry_profile(row, True)['registry_events'][0]
        self.assertEqual(event['id'], 123456789012)
        self.assertTrue(event['cancelled'])
        self.assertContains(self.client.get(f'/companies/{row.pk}/'), 'отменено')

        def failed_address(method, unp):
            if method == 'getAddressByRegNum':
                raise EndpointUnavailable('404')
            return get(method, unp)

        with patch('crm.egr.Client.get', side_effect=failed_address):
            row = enrich(Client(), unp)
        self.assertTrue(row.contacts.filter(current=True, kind='phone').exists())
        self.assertEqual(row.source_data['section_checks']['current_addresses']['state'], 'endpoint_unavailable')
        self.assertTrue(row.source_data['section_checks']['current_addresses']['last_success'])
