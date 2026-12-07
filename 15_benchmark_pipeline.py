"""SPY/QQQ -> immutable FMP caches -> validation -> market_index_daily.

Python 3.10+. Only load needs mysql-connector-python.
Usage: python 15_benchmark_pipeline.py download|check|load
Default window: 2021-11-14 through 2026-11-13 (project snapshot).
API key: FMP_API_KEY environment variable or hidden interactive prompt.
Raw OHLC/volume: historical-price-eod/non-split-adjusted.
Adjusted close: historical-price-eod/dividend-adjusted (splits + dividends).
Both endpoints name their prices adjOpen/adjHigh/adjLow/adjClose;
the endpoint, NOT the field name, determines adjustment semantics.
Docs: https://site.financialmodelingprep.com/faqs?code=chart
Existing differing database rows cause rollback, never silent overwrite.
Reports are local JSON; this script only writes market_index_daily in MySQL.
"""

import argparse
import getpass
import hashlib
import json
import os
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = Path(__file__).resolve().parent
BENCHMARKS = {'SPY': 'SPDR S&P 500 ETF Trust', 'QQQ': 'Invesco QQQ Trust'}
ENDPOINTS = {
    'raw': 'historical-price-eod/non-split-adjusted',
    'adj': 'historical-price-eod/dividend-adjusted',
}
FIELDS = ['symbol', 'trade_date', 'benchmark_name', 'benchmark_type', 'currency',
          'raw_open', 'raw_high', 'raw_low', 'raw_close', 'volume', 'adj_close',
          'raw_endpoint', 'adj_endpoint', 'raw_fetched_at', 'adj_fetched_at', 'source']
VALUE_FIELDS = [f for f in FIELDS if not f.endswith('_fetched_at')]


class ValidationError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc)


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    os.replace(tmp, path)


@contextmanager
def local_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        handle.write(b'0')
        handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def metadata(symbol, kind, start, end):
    return {'cache_version': 'benchmarks-v1', 'endpoint': ENDPOINTS[kind],
            'parameters': {'symbol': symbol, 'from': str(start), 'to': str(end)}}


def cache_path(root, meta):
    digest = hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()
    return root / (digest + '.json')


def read_cache(root, meta):
    path = cache_path(root, meta)
    obj = json.loads(path.read_text(encoding='utf-8'), parse_float=Decimal)
    if any(obj.get(k) != v for k, v in meta.items()):
        raise ValidationError('Cache metadata mismatch: ' + str(path))
    raw = obj['response_text']
    if hashlib.sha256(raw.encode()).hexdigest() != obj['response_sha256']:
        raise ValidationError('Cache response checksum mismatch: ' + str(path))
    records = json.loads(raw, parse_float=Decimal)
    if not isinstance(records, list):
        raise ValidationError('Response must be a JSON array')
    fetched = datetime.fromisoformat(obj['fetched_at_utc'])
    if fetched.tzinfo is None:
        raise ValidationError('Cache timestamp must include timezone')
    return records, fetched.astimezone(timezone.utc).replace(tzinfo=None), path


def fetch(meta, key):
    url = 'https://financialmodelingprep.com/stable/' + meta['endpoint'] + '?' + urlencode(
        {**meta['parameters'], 'apikey': key})
    for attempt in range(4):
        try:
            with urlopen(Request(url, headers={'User-Agent': 'DSCI551-Benchmarks/1'}), timeout=45) as response:
                raw = response.read().decode('utf-8-sig')
            try:
                parsed = json.loads(raw)
            except ValueError:
                raise ValidationError('FMP response is not JSON; body not logged') from None
            if not isinstance(parsed, list):
                raise ValidationError('FMP returned an error/object; check endpoint access. Body not logged.')
            return raw
        except HTTPError as exc:
            status = exc.code
            retry = exc.headers.get('Retry-After', '')
            exc.close()
            if status not in (429, 500, 502, 503, 504) or attempt == 3:
                raise ValidationError(f'FMP HTTP {status}; check access/quota. No fallback price basis.') from None
            delay = max(2 ** (attempt + 1), int(retry) if retry.isdigit() else 0)
            if delay > 60:
                raise ValidationError('Long Retry-After; resume later') from None
            time.sleep(delay)
        except (URLError, TimeoutError, OSError):
            if attempt == 3:
                raise ValidationError('Network failure after retries; URL and credentials not logged') from None
            time.sleep(2 ** (attempt + 1))


def download(args, report):
    key = None
    for symbol in args.symbols:
        for kind in ENDPOINTS:
            meta = metadata(symbol, kind, args.start, args.end)
            path = cache_path(args.cache_dir, meta)
            reused = path.exists()
            if not reused:
                if key is None:
                    key = os.environ.get('FMP_API_KEY', '').strip() or getpass.getpass('FMP API key (hidden): ').strip()
                    if not key:
                        raise ValidationError('Empty API key')
                raw = fetch(meta, key)
                save_json(path, {**meta, 'fetched_at_utc': now().isoformat(),
                                 'response_sha256': hashlib.sha256(raw.encode()).hexdigest(),
                                 'response_text': raw})
                time.sleep(60 / args.rpm)
            records, _, _ = read_cache(args.cache_dir, meta)
            report['downloads'].append({'symbol': symbol, 'kind': kind, 'rows': len(records),
                                        'cache_file': str(path), 'reused': reused})
            print(f'[DOWNLOAD] {symbol} {kind}: {len(records)} rows; reused={reused}', flush=True)


def number(value, field, integer=False):
    if value is None or isinstance(value, bool):
        raise ValidationError('Missing/invalid ' + field)
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        raise ValidationError('Non-numeric ' + field) from None
    if not n.is_finite():
        raise ValidationError('Non-finite ' + field)
    if integer:
        if n < 0 or n != n.to_integral_value() or n > 18446744073709551615:
            raise ValidationError('Invalid unsigned integer ' + field)
        return int(n)
    if n <= 0 or n >= Decimal('1e26'):
        raise ValidationError('Price outside DECIMAL(38,12) range: ' + field)
    with localcontext() as context:
        context.prec = 50
        rounded = n.quantize(Decimal('0.000000000001'))
    if rounded <= 0 or rounded >= Decimal('1e26'):
        raise ValidationError('Price cannot be stored: ' + field)
    return rounded


def validate_series(records, symbol, start, end):
    if not records:
        raise ValidationError(symbol + ': empty endpoint response')
    output = {}
    for record in records:
        if not isinstance(record, dict) or record.get('symbol') != symbol:
            raise ValidationError(symbol + ': missing/mismatched response symbol')
        day = date.fromisoformat(record['date'])
        if not start <= day <= end:
            raise ValidationError(symbol + ': response date outside requested window')
        if day in output:
            raise ValidationError(symbol + ': duplicate date ' + str(day))
        if day.weekday() >= 5:
            raise ValidationError(symbol + ': unexpected weekend record ' + str(day))
        # The API field names are the same on raw and adjusted endpoints.
        o, h, l, c = [number(record.get(k), k) for k in ('adjOpen', 'adjHigh', 'adjLow', 'adjClose')]
        if not l <= min(o, c) <= max(o, c) <= h:
            raise ValidationError(symbol + ': invalid OHLC ordering on ' + str(day))
        output[day] = (o, h, l, c, number(record.get('volume'), 'volume', integer=True))
    days = sorted(output)
    if (days[0] - start).days > 7 or (end - days[-1]).days > 7:
        raise ValidationError(symbol + ': history does not reach requested boundaries (7-day tolerance)')
    if any((b - a).days > 7 for a, b in zip(days, days[1:])):
        raise ValidationError(symbol + ': gap longer than 7 calendar days')
    return output


def prepare(args, report):
    rows = []
    calendars = {}
    for symbol in args.symbols:
        series, fetched = {}, {}
        for kind in ENDPOINTS:
            records, fetched[kind], path = read_cache(args.cache_dir, metadata(symbol, kind, args.start, args.end))
            series[kind] = validate_series(records, symbol, args.start, args.end)
            report['cache_evidence'].append({'symbol': symbol, 'kind': kind, 'file': str(path),
                                            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        if set(series['raw']) != set(series['adj']):
            raise ValidationError(symbol + ': raw/adjusted date sets differ; no partial join allowed')
        days = sorted(series['raw'])
        calendars[symbol] = set(days)
        for day in days:
            o, h, l, c, v = series['raw'][day]
            rows.append(dict(zip(FIELDS, [symbol, day, BENCHMARKS[symbol], 'etf', 'USD',
                                         o, h, l, c, v, series['adj'][day][3],
                                         ENDPOINTS['raw'], ENDPOINTS['adj'],
                                         fetched['raw'], fetched['adj'], 'fmp'])))
        report['coverage'].append({'symbol': symbol, 'rows': len(days), 'first_date': str(days[0]),
                                   'last_date': str(days[-1]),
                                   'zero_volume_days': sum(series['raw'][d][4] == 0 for d in days)})
        print(f'[CHECK] {symbol}: {len(days)} rows, {days[0]} to {days[-1]}', flush=True)
    if len(calendars) > 1 and any(s != next(iter(calendars.values())) for s in calendars.values()):
        raise ValidationError('SPY/QQQ dates differ; review missing sessions before loading')
    report['records_ready'] = len(rows)
    report['coverage_note'] = 'Endpoint and cross-symbol date equality + 7-day gap/boundary checks; not a full exchange-calendar audit.'
    return rows


def load_rows(conn, rows):
    counts = Counter(inserted=0, unchanged=0)
    cur = conn.cursor(dictionary=True)
    try:
        conn.start_transaction()
        cur.execute('SHOW COLUMNS FROM market_index_daily')
        if not set(FIELDS) <= {r['Field'] for r in cur.fetchall()}:
            raise ValidationError('market_index_daily schema does not match required columns')
        for row in rows:
            key = (row['symbol'], row['trade_date'])
            cur.execute('SELECT * FROM market_index_daily WHERE symbol=%s AND trade_date=%s FOR UPDATE', key)
            old = cur.fetchone()
            if old:
                if any(old[f] != row[f] for f in VALUE_FIELDS):
                    raise ValidationError(f'Existing benchmark values differ for {key}; transaction rolled back; review required')
                counts['unchanged'] += 1
                continue
            cur.execute('INSERT INTO market_index_daily (' + ','.join(FIELDS) + ') VALUES (' +
                        ','.join(['%s'] * len(FIELDS)) + ')', tuple(row[f] for f in FIELDS))
            counts['inserted'] += 1
        # Confirm exact persisted values before committing both benchmarks together.
        for row in rows:
            cur.execute('SELECT * FROM market_index_daily WHERE symbol=%s AND trade_date=%s',
                        (row['symbol'], row['trade_date']))
            stored = cur.fetchone()
            if not stored or any(stored[f] != row[f] for f in VALUE_FIELDS):
                raise ValidationError('Post-write verification failed; transaction rolled back')
        conn.commit()
        return dict(counts)
    except BaseException:
        conn.rollback()
        raise
    finally:
        cur.close()


def load(rows):
    import mysql.connector
    host = input('MySQL host [localhost]: ').strip() or 'localhost'
    port = int(input('MySQL port [3306]: ').strip() or '3306')
    user = input('MySQL username [root]: ').strip() or 'root'
    password = getpass.getpass('MySQL password (hidden): ')
    conn = mysql.connector.connect(host=host, port=port, user=user, password=password,
                                   database='dsci551_project_quant', charset='utf8mb4', connection_timeout=10)
    locked = False
    try:
        cur = conn.cursor()
        cur.execute("SET SESSION time_zone = '+00:00'")
        cur.execute("SELECT GET_LOCK('dsci551_benchmark_loader',0)")
        locked = cur.fetchone()[0] == 1
        cur.close()
        conn.commit()
        if not locked:
            raise ValidationError('Another benchmark loader is running')
        return load_rows(conn, rows)
    finally:
        conn.rollback()
        if locked:
            cur = conn.cursor()
            cur.execute("SELECT RELEASE_LOCK('dsci551_benchmark_loader')")
            cur.fetchall()
            cur.close()
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['download', 'check', 'load'])
    parser.add_argument('--symbols', default='SPY,QQQ', help='SPY and/or QQQ only')
    parser.add_argument('--from-date', default='2021-11-14')
    parser.add_argument('--to-date', default='2026-11-13')
    parser.add_argument('--cache-dir', type=Path, default=BASE / 'data/benchmarks_v1/cache')
    parser.add_argument('--report-dir', type=Path, default=BASE / 'data/benchmarks_v1/reports')
    parser.add_argument('--rpm', type=float, default=60)
    args = parser.parse_args()
    tag = now().strftime('%Y%m%dT%H%M%S%fZ')
    report = {'phase': args.command, 'version': 'benchmarks-v1', 'started_at_utc': now().isoformat(),
              'date_from': args.from_date, 'date_to': args.to_date,
              'downloads': [], 'cache_evidence': [], 'coverage': [], 'status': 'running'}
    code = 0
    try:
        args.symbols = list(dict.fromkeys(s.strip().upper() for s in args.symbols.split(',') if s.strip()))
        if not args.symbols or set(args.symbols) - BENCHMARKS.keys():
            raise ValidationError('Only SPY and QQQ are supported by this version')
        args.start, args.end = date.fromisoformat(args.from_date), date.fromisoformat(args.to_date)
        if not args.start <= args.end < now().date() or not 0 < args.rpm <= 300:
            raise ValidationError('Invalid dates/rpm; end date must precede current UTC date')
        report['symbols'] = args.symbols
        with local_lock(args.cache_dir / 'pipeline.lock'):
            if args.command == 'download':
                download(args, report)
            rows = prepare(args, report)  # load always revalidates; check never connects to MySQL.
            if args.command == 'load':
                report['database_result'] = load(rows)
            report['status'] = 'committed' if args.command == 'load' else 'validated'
    except (Exception, KeyboardInterrupt) as exc:
        code = 1
        report['status'] = 'failed'
        # Only controlled validation errors are printed, to avoid leaking network/DB credentials.
        report['error'] = str(exc) if isinstance(exc, ValidationError) else type(exc).__name__
        print('[STOPPED]', report['error'], flush=True)
    report.update(exit_code=code, completed_at_utc=now().isoformat())
    path = args.report_dir / f'benchmark_{args.command}_{tag}.json'
    save_json(path, report)
    print('Summary:', path)
    if code == 0:
        print('[SUCCESS]', report.get('database_result', {'records_ready': report['records_ready']}))
    return code


if __name__ == '__main__':
    sys.exit(main())
