"""Sequential, auditable EGR transport. Never converts failures into empty data."""
import json
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from urllib.parse import quote
from django.conf import settings
from django.utils.timezone import now
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from .models import Receipt, SourceControl

BASE = 'https://egr.gov.by/api/v2/egr/'
class SourceError(Exception): pass
class EndpointUnavailable(SourceError): pass
class InvalidResponse(SourceError): pass
class TransientError(SourceError): pass
class SourcePaused(SourceError): pass
class SourceCancelled(SourceError): pass

def retry_after_seconds(headers):
    raw = headers.get('Retry-After') if headers else None
    if not raw:
        return 0
    if raw.isascii() and raw.isdecimal():
        return int(raw)
    try:
        retry_at = parsedate_to_datetime(raw)
        return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0


class Client:
    def __init__(self,lease=None):
        self.last_request = 0
        self.lease = lease
    def ensure_active(self,lock=False):
        from crm.local_runtime import stop_requested
        if stop_requested(): raise SourceCancelled('Локальная программа останавливается')
        if self.lease:
            from .leases import assert_current
            assert_current(self.lease,lock=lock)
        elif SourceControl.objects.filter(pk=1,paused=True).exists():
            raise SourcePaused('Источник приостановлен')
    def get(self,method,*args):
        self.ensure_active()
        if method.endswith('ByPeriod') and not settings.EGR_LEGACY_PERIOD:
            raise EndpointUnavailable('Метод ЕГР за период отключён. Используйте снимки действующих субъектов.')
        url = BASE + method + '/' + '/'.join(quote(str(x), safe='') for x in args)
        snapshot = method == 'getRegNumByState'
        limit = 20_000_000 if snapshot else 10_000_000
        for attempt in range(3):
            wait = max(0, 5 - (time.monotonic() - self.last_request))
            if self.lease:
                previous = SourceControl.objects.filter(pk=1).values_list('next_request_at', flat=True).first()
                if previous:
                    wait = max(wait, (previous - now()).total_seconds())
            time.sleep(wait)
            self.ensure_active()
            self.last_request = time.monotonic()
            if self.lease:
                from .leases import renew
                if not renew(self.lease):
                    raise SourceCancelled('Сбор отменён, приостановлен или блокировка истекла')
                SourceControl.objects.filter(pk=1, lease_owner=self.lease).update(
                    next_request_at=now() + timedelta(seconds=5),
                )
            try:
                with urlopen(Request(url,headers={'Accept':'application/json'}),timeout=120 if snapshot else 30) as response:
                    status = response.status
                    headers = getattr(response, 'headers', None)
                    body = response.read(limit + 1)
            except HTTPError as exc:
                with exc:
                    status, headers = exc.code, exc.headers
                    body = exc.read(limit + 1)
            except (URLError, TimeoutError, OSError, IncompleteRead) as exc:
                self.ensure_active()
                if attempt < 2:
                    time.sleep(2**(attempt+1)); continue
                raise TransientError(f'Не удалось подключиться к ЕГР ({type(exc).__name__}). Проверьте интернет, доступ к egr.gov.by и настройки сертификатов. Отсутствие данных не установлено.') from exc
            self.ensure_active()
            Receipt.objects.create(url=BASE + method,status=status,body='')
            retry_after = retry_after_seconds(headers) if status in (429, 502, 503, 504) else 0
            if status in (401,403,429) or retry_after > 60:
                reason = f'HTTP {status}: {method}'
                if retry_after:
                    reason += f'. Сервер просит подождать {retry_after:.0f} с перед возобновлением.'
                paused = {'paused': True, 'reason': reason,
                          'retry_after': now() + timedelta(seconds=min(retry_after, 2_147_483_647)) if retry_after else None}
                if self.lease:
                    changed = SourceControl.objects.filter(
                        pk=1, lease_owner=self.lease, generation=int(self.lease.split(':', 1)[0]),
                    ).update(**paused)
                    if not changed:
                        raise SourceCancelled('Ограничение относится к отменённому сбору')
                else:
                    SourceControl.objects.update_or_create(pk=1, defaults=paused)
                raise SourcePaused(f'{reason} Источник приостановлен.')
            if status in (502, 503, 504) and attempt < 2:
                time.sleep(max(retry_after, 2**(attempt+1))); continue
            if status == 204:
                return []
            if status == 404:
                raise EndpointUnavailable(f'HTTP 404: метод {method} недоступен')
            if status in (502, 503, 504):
                raise TransientError(f'HTTP {status}: временный сбой ЕГР')
            if status != 200:
                raise SourceError(f'HTTP {status}')
            if len(body) > limit:
                raise InvalidResponse('Ответ превышает допустимый размер.')
            content_length = headers.get('Content-Length') if headers else None
            if content_length and content_length.isascii() and content_length.isdecimal() and len(body) != int(content_length):
                raise InvalidResponse('Длина ответа ЕГР не совпадает с заявленной.')
            try:
                data = json.loads(body, parse_float=str)
            except ValueError as exc:
                raise InvalidResponse('Некорректный JSON') from exc
            if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
                raise InvalidResponse('Ожидался массив объектов')
            if method.endswith('ByRegNum') and any(str(row.get('ngrn')) != str(args[0]) for row in data):
                raise InvalidResponse('Запись ЕГР не соответствует запрошенному УНП')
            return data
        raise SourceError(f'HTTP {status}')
