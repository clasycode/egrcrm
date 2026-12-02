"""Look up a reproducible Windows pilot sample without opening the CRM database."""
import csv
import json
from pathlib import Path
import random
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from export_egr import URL

METHODS = ('getBaseInfoByRegNum', 'getShortInfoByRegNum',
           'getAddressByRegNum', 'getVEDByRegNum')
FIELDS = ('UNP', 'name', 'registration_date_raw', 'state', 'phone', 'email',
          'website', 'oked', 'base_status', 'name_status', 'address_status', 'oked_status')


class Registry:
    next_request = 0

    def get(self, method, unp):
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 5
        url = URL.rsplit('/', 2)[0] + f'/{method}/{unp}'
        try:
            with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=30) as reply:
                if reply.status == 204:
                    return 'no_data', []
                records = json.loads(reply.read(2_000_001))
            if not isinstance(records, list) or any(
                not isinstance(row, dict) or str(row.get('ngrn')) != unp for row in records
            ):
                return 'invalid_response', []
            return ('ok' if records else 'no_data'), records
        except HTTPError as error:
            with error:
                if error.code in (401, 403, 429):
                    raise SystemExit(f'EGR stopped the run (HTTP {error.code}). Existing CSV rows were saved.')
                return f'http_{error.code}', []
        except (URLError, OSError):
            return 'network_error', []
        except ValueError:
            return 'invalid_response', []


def safe(value):
    text = str(value or '')
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def collect(registry, unp):
    outcomes, sections = zip(*(registry.get(method, unp) for method in METHODS))
    base, names, addresses, activities = sections
    base = base[0] if len(base) == 1 else {}
    names = [row for row in names if row.get('cact') != '-']
    addresses = [row for row in addresses if row.get('cact') != '-' and
                 (row.get('cact') == '+' or not row.get('dto'))]
    activities = [row for row in activities if row.get('cact') != '-']

    def values(rows, key):
        return ' / '.join(dict.fromkeys(str(row[key]) for row in rows if row.get(key)))

    state = base.get('nsi00219')
    state = state.get('vnsostk') or state.get('nksost') if isinstance(state, dict) else ''
    codes = [row['nsi00114'] for row in activities
             if isinstance(row.get('nsi00114'), dict) and row['nsi00114'].get('vkvdn') != '00000']
    labels = [{'name': row.get('vnaim') or row.get('vn') or row.get('vfn') or row.get('vfio')}
              for row in names]
    return [safe(value) for value in (unp, values(labels, 'name'), base.get('dfrom'), state,
                                     values(addresses, 'vtels'), values(addresses, 'vemail'),
                                     values(addresses, 'vsite'), values(codes, 'vkvdn'), *outcomes)]


def main():
    directory = Path(__file__).resolve().parent
    inputs = sorted(directory.glob('egr-active-*.csv'), key=lambda path: path.stat().st_mtime)
    if not inputs:
        raise SystemExit('Put your egr-active-*.csv next to Test-100-EGR.bat, then run it again.')
    source = inputs[-1]
    with source.open(encoding='utf-8-sig', newline='') as stream:
        unps = sorted({row['UNP'] for row in csv.DictReader(stream)
                      if re.fullmatch(r'[0-9]{9}', row.get('UNP') or '')})
    if len(unps) < 100:
        raise SystemExit('The input CSV must contain at least 100 distinct UNPs.')
    sample = random.Random(100).sample(unps, 100)
    output = directory / f'egr-test-100-{source.stem}.csv'
    completed = set()
    if output.exists():
        with output.open(encoding='utf-8-sig', newline='') as stream:
            completed = {row['UNP'] for row in csv.DictReader(stream)}
    registry = Registry()
    with output.open('a', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        if not completed:
            writer.writerow(FIELDS)
            stream.flush()
        for index, unp in enumerate(sample, 1):
            if unp not in completed:
                writer.writerow(collect(registry, unp))
                stream.flush()
                print(f'{index}/100', flush=True)
    print(f'Done: {output}')


if __name__ == '__main__':
    main()
