"""Read and compare official Treasury observations."""
import asyncio
import hashlib
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from apify import Actor

BASE = 'https://api.fiscaldata.treasury.gov/services/api/fiscal_service/'
RATES, DEBT, FX = 'avg_interest_rates', 'debt_to_penny', 'rates_of_exchange'
# API version, metric, unit, series dimensions, optional filter
SOURCES = {
    RATES: ('v2', 'avg_interest_rate_amt', 'percent', ('security_type_desc', 'security_desc'), 'security'),
    DEBT: ('v2', 'tot_pub_debt_out_amt', 'USD', (), None),
    FX: ('v1', 'exchange_rate', 'currency per USD', ('country_currency_desc',), 'currency'),
}
EVENT = 'record-monitored'  # Proposed $0.003 per observation, controlled by platform pricing.


def options(raw, today):
    config = {'dataset': 'all', 'daysBack': 365, 'maxItems': 100, **raw}
    if config['dataset'] not in (*SOURCES, 'all'):
        raise ValueError('Unknown dataset')
    for key, ceiling in [('daysBack', 36500), ('maxItems', 10000)]:
        if type(config[key]) is not int or not 1 <= config[key] <= ceiling:
            raise ValueError(f'{key} must be an integer from 1 to {ceiling}')
    for key in ('currency', 'security'):
        if key in config:
            text = config[key]
            if not isinstance(text, str) or not re.fullmatch(r"[\w .&'()/+-]{1,120}", text.strip()):
                raise ValueError(f'Invalid {key}')
            config[key] = text.strip()
    start = config.get('startDate', (today - timedelta(days=config['daysBack'] - 1)).isoformat())
    if not isinstance(start, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', start) or date.fromisoformat(start) > today:
        raise ValueError('Expected a startDate through today, YYYY-MM-DD')
    return dict(config, startDate=start, endDate=today.isoformat())


def endpoint(name):
    return f'{BASE}{SOURCES[name][0]}/accounting/od/{name}'


def query(name, config, page):
    key = SOURCES[name][-1]
    rule = f"record_date:gte:{config['startDate']},record_date:lte:{config['endDate']}"
    if key in config:
        field = 'security_desc' if key == 'security' else 'currency'
        rule += f',{field}:eq:{config[key]}'
    order = '-record_date,' + ('-effective_date,' if name == FX else '') + 'src_line_nbr'
    return endpoint(name) + '?' + urlencode({'filter': rule, 'sort': order, 'page[size]': 500, 'page[number]': page})


def fetch(url):
    for attempt in range(4):
        time.sleep(0.5)
        delay = 2 ** attempt
        try:
            with urlopen(Request(url, headers={'User-Agent': 'FiscalMonitor/1.0'}), timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                raise
            retry = error.headers.get('Retry-After', '')
            if retry.isdigit():
                delay = max(delay, int(retry))
                if delay > 60:
                    raise
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, json.JSONDecodeError):
            if attempt == 3:
                raise
        time.sleep(delay)


def number(value):
    if value is None or str(value).strip().lower() in ('', 'null', 'n/a', '-'):
        return None
    try:
        result = Decimal(str(value).strip().replace(',', ''))
    except InvalidOperation as exc:
        raise ValueError('Invalid Treasury number') from exc
    if not result.is_finite() or abs(result) > Decimal('1e40'):
        raise ValueError('Out-of-range Treasury number')
    return result


def collect(name, config, loader=fetch):
    _, field, unit, dimensions, _ = SOURCES[name]
    selected, seen, pending = [], set(), {}
    page = 1
    while True:
        payload = loader(query(name, config, page))
        for raw in payload['data']:
            series = ' / '.join(raw[k] for k in dimensions) or 'Total public debt outstanding'
            stamp = raw['record_date']
            identity = (series, stamp)
            if identity in seen:
                continue  # Newest effective revision wins.
            seen.add(identity)
            value = number(raw[field])
            if series in pending:
                row, newer = pending.pop(series)
                row['previousDate'] = stamp
                if newer is not None and value is not None:
                    row['delta'] = float(newer - value)
            if len(selected) < config['maxItems']:
                row = dict(dataset=name, recordDate=stamp, series=series, unit=unit,
                           value=float(value) if value is not None else None,
                           valueExact=str(value) if value is not None else None,
                           previousDate=None, delta=None, sourceUrl=endpoint(name))
                selected.append(row)
                pending[series] = row, value
            elif not pending:
                return selected
        if not payload['data'] or page >= int(payload['meta']['total-pages']):
            return selected
        page += 1


def monitor(config, loader=fetch):
    names = SOURCES if config['dataset'] == 'all' else [config['dataset']]
    streams = [iter(collect(name, config, loader)) for name in names]
    rows = []
    while streams:
        for stream in streams.copy():
            item = next(stream, None)
            if item is None:
                streams.remove(stream)
            else:
                rows.append(item)
                if len(rows) == config['maxItems']:
                    return rows
    return rows


def event_key(row):
    identity = [row[k] for k in ('dataset', 'series', 'recordDate')]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


async def emit(rows, actor=Actor):
    manager = actor.get_charging_manager() if actor.is_at_home() else None
    ppe = manager and manager.get_pricing_info().is_pay_per_event
    if not ppe:
        for offset in range(0, len(rows), 100):
            await actor.push_data(rows[offset:offset + 100])
        return
    for row in rows:
        remaining = manager.calculate_max_event_charge_count_within_limit(EVENT)
        if remaining is not None and remaining <= 0:
            break
        result = await actor.charge(EVENT, count=1, idempotency_key=event_key(row))
        if result.charged_count != 1:
            break
        await actor.push_data(row)


async def main():
    async with Actor:
        config = options(await Actor.get_input() or {}, datetime.now(timezone.utc).date())
        await emit(await asyncio.to_thread(monitor, config))


if __name__ == '__main__':
    asyncio.run(main())
