"""Keep daily UTC request totals for the American Retirement Plan on the private host."""
import csv
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TOKEN = Path('/run/autonomy-keycache/ara-analytics/cloudflare-analytics-token')
OUTPUT = Path('/opt/autonomy/data/private/american-retirement-plan')
QUERY = """
query Counts($account: String!, $from: Time!, $to: Time!) {
  viewer {
    accounts(filter: {accountTag: $account}) {
      workersInvocationsAdaptive(limit: 32, filter: {
        scriptName: "american-retirement-plan", datetime_geq: $from, datetime_lt: $to
      }) { dimensions { date } sum { requests } }
    }
  }
}"""


def fetch(account, token, start, stop):
    variables = {'account': account, 'from': f'{start}T00:00:00Z', 'to': f'{stop}T00:00:00Z'}
    req = urllib.request.Request(
        'https://api.cloudflare.com/client/v4/graphql',
        data=json.dumps({'query': QUERY, 'variables': variables}).encode(),
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        payload = json.load(response)
    if payload.get('errors'):
        raise RuntimeError('Cloudflare rejected the daily request count query')
    account_data, = payload['data']['viewer']['accounts']
    totals = {}
    for row in account_data['workersInvocationsAdaptive']:
        day = date.fromisoformat(row['dimensions']['date'])
        count = row['sum']['requests']
        if not start <= day < stop or type(count) is not int or count < 0:
            raise ValueError('Invalid date or request count')
        totals[day] = count
    return totals


def report(counts):
    peak = max(counts.values(), default=0) or 1
    rows = ''.join(
        f'<tr><th>{day}</th><td><span style="width:{100 * counts[day] / peak:.2f}%"></span></td>'
        f'<td>{counts[day]:,}</td></tr>' for day in sorted(counts, reverse=True)
    )
    return """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Daily requests · American Retirement Plan</title>
<style>
body{max-width:42rem;margin:3rem auto;padding:0 1rem;background:#faf8f2;color:#143d39;
font:16px/1.5 system-ui;font-variant-numeric:tabular-nums}
h1{font:normal 2.2rem Georgia;margin:.3rem 0}p{margin:0 0 1.5rem}
table{width:100%;border-collapse:collapse}th,td{padding:.6rem 0;border-top:1px solid #d2ddd6}
th{text-align:left;font-weight:500;width:7rem}td:last-child{text-align:right;width:5rem}
span{display:block;height:.85rem;background:#00684e}
</style><body>American Retirement Plan<h1>Daily requests</h1>
<p>UTC · Includes repeat requests and link previews.</p>
<table aria-label="Requests by day"><tbody>""" + rows + '</tbody></table></body></html>'


def collect(account, first_day, today, output=OUTPUT, key=TOKEN):
    if not key.is_file() or today <= first_day:
        return
    # Re-read completed days within the metrics window after a cold vault or late reporting.
    start = max(first_day, today - timedelta(days=30))
    latest = fetch(account, key.read_text().strip(), start, today)
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    history = output / 'daily.csv'
    counts = {}
    if history.exists():
        with history.open() as stream:
            for row in csv.DictReader(stream):
                counts[date.fromisoformat(row['date'])] = int(row['count'])
    for i in range((today - start).days):
        day = start + timedelta(days=i)
        counts[day] = latest.get(day, counts.get(day, 0))
    records = 'date,count\n' + ''.join(f'{day},{counts[day]}\n' for day in sorted(counts))
    for path, content in [(history, records), (output / 'index.html', report(counts))]:
        temp = path.with_suffix('.tmp')
        temp.write_text(content, encoding='utf-8')
        temp.replace(path)


if __name__ == '__main__':
    os.umask(0o077)
    collect(sys.argv[1], date.fromisoformat(sys.argv[2]), datetime.now(timezone.utc).date())
