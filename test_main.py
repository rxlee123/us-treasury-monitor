import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest

import main as m

TODAY = m.date(2024, 3, 1)


def config(**kwargs):
    return m.options(kwargs, TODAY)


def raw(day, value, series='Bills'):
    return dict(record_date=f'2024-02-{day:02}', security_type_desc='Marketable',
                security_desc=series, country_currency_desc=series,
                avg_interest_rate_amt=value, exchange_rate=value, tot_pub_debt_out_amt=value)


def page(*rows, total=1):
    return {'meta': {'total-pages': total}, 'data': list(rows)}


@pytest.mark.parametrize('name', m.SOURCES)
def test_endpoint(name):
    version = 'v1' if name == m.FX else 'v2'
    assert m.endpoint(name) == f'https://api.fiscaldata.treasury.gov/services/api/fiscal_service/{version}/accounting/od/{name}'


@pytest.mark.parametrize('name,extra', [(m.RATES, ',security_desc:eq:Treasury Bills'), (m.DEBT, ''), (m.FX, ',currency:eq:Yen')])
def test_query(name, extra):
    params = parse_qs(urlsplit(m.query(name, config(daysBack=2, security='Treasury Bills', currency='Yen'), 3)).query)
    assert params['filter'] == ['record_date:gte:2024-02-29,record_date:lte:2024-03-01' + extra]
    assert params['page[number]'] == ['3']
    assert params['sort'][0].startswith('-record_date,')
    assert ('-effective_date' in params['sort'][0]) == (name == m.FX)


@pytest.mark.parametrize('days,start', [(1, '2024-03-01'), (2, '2024-02-29'), (61, '2024-01-01'), (62, '2023-12-31')])
def test_window(days, start):
    assert config(daysBack=days)['startDate'] == start


def test_explicit_start():
    assert config(startDate='2020-01-01', daysBack=1)['startDate'] == '2020-01-01'


@pytest.mark.parametrize('key,invalid', [(k, v) for k in ['maxItems', 'daysBack'] for v in [0, -5, False, 2.1, '2', 40000]] + [
    ('dataset', 'invalid'), ('dataset', None), ('currency', 'x,field:eq:1'), ('security', '  '), ('security', 5),
    ('startDate', '2024-03-02'), ('startDate', '2023-02-29'), ('startDate', '20230101'), ('startDate', None)])
def test_invalid(key, invalid):
    with pytest.raises(ValueError):
        config(**{key: invalid})


@pytest.mark.parametrize('text,expected', [(None, None), ('-', None), ('Null', None), ('N/A', None), (' ', None),
    ('1,234.50', '1234.50'), ('0', '0'), (42, '42'), (' -1.09 ', '-1.09'), (0.75, '0.75')])
def test_number(text, expected):
    assert m.number(text) == (m.Decimal(expected) if expected is not None else None)


@pytest.mark.parametrize('bad', ['NaN', 'Infinity', 'oops', '1e90', True])
def test_bad_numbers(bad):
    with pytest.raises(ValueError):
        m.number(bad)


@pytest.mark.parametrize('name', m.SOURCES)
@pytest.mark.parametrize('new,old,delta', [('40806765587446.26', '40806765587446.25', 0.01), ('1', '3', -2), ('2', '2', 0), (None, '3', None), ('1', None, None)])
def test_comparison_across_pages(name, new, old, delta):
    loader = Mock(side_effect=[page(raw(2, new), total=2), page(raw(2, 999), raw(1, old), total=2)])
    result = m.monitor(config(dataset=name, maxItems=1), loader)
    assert len(result) == 1 and result[0]['delta'] == delta
    assert result[0]['previousDate'] == '2024-02-01'
    assert result[0]['valueExact'] == new
    assert 'page%5Bnumber%5D=2' in loader.call_args.args[0]


def test_series_isolation():
    payload = page(raw(3, 2), raw(3, 42, 'Notes'), raw(2, 1), raw(2, 32, 'Notes'))
    rows = m.collect(m.RATES, config(), lambda _: payload)
    assert [r['delta'] for r in rows] == [1, 10, None, None]


def test_empty():
    assert m.monitor(config(), lambda _: page()) == []


@pytest.mark.parametrize('limit', [1, 2, 3, 4, 6, 10])
def test_global_cap(limit):
    rows = m.monitor(config(maxItems=limit), lambda _: page(raw(2, 3), raw(1, 2)))
    assert [r['dataset'] for r in rows] == (list(m.SOURCES) * 2)[:limit]


@pytest.mark.parametrize('code', [408, 429, 500, 502, 503, 504, None])
def test_retry(monkeypatch, code):
    error = m.HTTPError('', code, '', {'Retry-After': '5'}, None) if code else TimeoutError()
    opener = Mock(side_effect=[error, io.BytesIO(b'{"data":[]}')])
    sleep = Mock()
    monkeypatch.setattr(m, 'urlopen', opener)
    monkeypatch.setattr(m.time, 'sleep', sleep)
    assert m.fetch(m.BASE) == {'data': []}
    assert [a.args[0] for a in sleep.call_args_list] == [0.5, 5 if code else 1, 0.5]


@pytest.mark.parametrize('code,count', [(400, 1), (404, 1), (403, 1), (503, 4)])
def test_failed_fetch(monkeypatch, code, count):
    opener = Mock(side_effect=m.HTTPError('', code, '', {}, None))
    monkeypatch.setattr(m, 'urlopen', opener)
    monkeypatch.setattr(m.time, 'sleep', Mock())
    with pytest.raises(m.HTTPError):
        m.fetch(m.BASE)
    assert opener.call_count == count


def actor_mock(home, ppe, remaining=None, charged=1):
    actor = Mock(push_data=AsyncMock(), charge=AsyncMock(return_value=SimpleNamespace(charged_count=charged)))
    actor.is_at_home.return_value = home
    manager = actor.get_charging_manager.return_value
    manager.get_pricing_info.return_value.is_pay_per_event = ppe
    manager.calculate_max_event_charge_count_within_limit.return_value = remaining
    return actor


@pytest.mark.parametrize('home,ppe', [(False, True), (True, False), (False, False)])
def test_bypass(home, ppe):
    actor = actor_mock(home, ppe)
    asyncio.run(m.emit([{}] * 101, actor))
    actor.charge.assert_not_awaited()
    assert actor.push_data.await_count == 2


@pytest.mark.parametrize('remaining,charged,calls,pushes', [(0, 1, 0, 0), (1, 0, 1, 0), (None, 1, 1, 1), (1, 1, 1, 1)])
def test_charge(remaining, charged, calls, pushes):
    actor = actor_mock(True, True, remaining, charged)
    rows = m.collect(m.DEBT, config(), lambda _: page(raw(1, 1)))
    asyncio.run(m.emit(rows, actor))
    assert actor.charge.await_count == calls
    assert actor.push_data.await_count == pushes
    if calls:
        actor.charge.assert_awaited_once_with('record-monitored', count=1, idempotency_key=m.event_key(rows[0]))


def test_key():
    rows = m.monitor(config(), lambda _: page(raw(2, 3), raw(1, 2)))
    assert len(set(map(m.event_key, rows))) == 6
    assert m.event_key(rows[0]) == m.event_key(dict(rows[0], delta=4))


def test_schema():
    root = Path(__file__).parent / '.actor'
    spec = json.loads((root / 'actor.json').read_text())
    inputs = json.loads((root / spec['input']).read_text())['properties']
    assert set(inputs['dataset']['enum']) == {'all', *m.SOURCES}
    output = json.loads((root / spec['output']).read_text())
    assert output['properties']['records']['template'] == '{{links.apiDefaultDatasetUrl}}/items'
    for row in m.monitor(config(), lambda _: page(raw(1, '1.2'))):
        assert set(row) == {'recordDate', 'value', 'valueExact', 'previousDate', 'delta', 'unit', 'series', 'dataset', 'sourceUrl'}
        assert json.loads(json.dumps(row, allow_nan=False)) == row
