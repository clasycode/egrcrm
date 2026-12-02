import csv
from datetime import datetime
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

URL = 'https://egr.gov.by/api/v2/egr/getRegNumByState/1'
LIMIT = 20_000_000


def export(body, directory):
    if len(body) > LIMIT:
        raise ValueError('Response exceeds 20 MB.')
    rows = json.loads(body)
    if not isinstance(rows, list) or not rows:
        raise ValueError('EGR returned an empty or invalid list.')
    unps = set()
    for row in rows:
        unp = str(row.get('ngrn', '')) if isinstance(row, dict) else ''
        if not re.fullmatch(r'[0-9]{9}', unp):
            raise ValueError('Invalid UNP in EGR response.')
        unps.add(unp)
    output = directory / f'egr-active-{datetime.now():%Y-%m-%d-%H%M%S-%f}.csv'
    with output.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['UNP'])
        writer.writerows((unp,) for unp in sorted(unps))
    return output, len(unps)


def main():
    request = Request(URL, headers={'Accept': 'application/json'})
    with urlopen(request, timeout=120) as response:
        if response.status != 200:
            raise ValueError(f'EGR returned HTTP {response.status}.')
        body = response.read(LIMIT + 1)
        length = response.headers.get('Content-Length')
        if length and len(body) != int(length):
            raise ValueError('Incomplete EGR response.')
    output, count = export(body, Path(__file__).resolve().parent)
    print(f'Unique UNPs: {count:,}\nCSV: {output}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f'Export failed: {error}')
