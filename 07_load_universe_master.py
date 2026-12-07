"""Validate the corrected frozen universe; optionally load MySQL master tables.
Default mode performs no network or database operations. Requires --load to write.
"""
import argparse
import csv
import getpass
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DATABASE = 'dsci551_project_quant'
ROOT = Path(__file__).resolve().parent


def utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def prepare(path, expected_hash):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError('Universe checksum mismatch. Use the CSV delivered with this script.')
    with path.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    seen = set()
    isins = set()
    for r in rows:
        key = r['exchange'], r['symbol']
        if key in seen:
            raise ValueError(f'Duplicate security: {key}')
        seen.add(key)
        if r['exchange'] not in {'NASDAQ', 'NYSE', 'AMEX'}:
            raise ValueError(f'Unexpected exchange: {key}')
        if r['security_type'] not in {'common_stock', 'adr'}:
            raise ValueError(f'Unexpected type: {key}')
        if not re.fullmatch(r'[A-Z0-9.\-]{1,20}', r['symbol']):
            raise ValueError(f'Invalid symbol: {key}')
        if not re.fullmatch(r'\d{10}', r['cik']) or int(r['cik']) == 0:
            raise ValueError(f'Invalid CIK: {key}')
        for field, limit in [('issuer_name', 255), ('sector', 100), ('industry', 150)]:
            if len(r[field]) > limit or (field == 'issuer_name' and not r[field]):
                raise ValueError(f'Invalid {field}: {key}')
        for field, length in [('country', 2), ('currency', 3)]:
            if r[field] and not re.fullmatch('[A-Z]{'+str(length)+'}', r[field]):
                raise ValueError(f'Invalid {field}: {key}')
        if r['isin']:
            if not re.fullmatch('[A-Z]{2}[A-Z0-9]{9}[0-9]', r['isin']):
                raise ValueError(f'Invalid ISIN: {key}')
            if r['isin'] in isins:
                raise ValueError(f'Repeated ISIN needs identity review: {key}')
            isins.add(r['isin'])
        # Inspect the instrument description after the issuer-name separator.
        description = r['official_security_name'].rsplit(' - ', 1)[-1]
        if re.match(r'(rights?\b|warrants?\b|units?\b)', description, re.I):
            raise ValueError(f'Out-of-scope instrument: {key}')
    groups = defaultdict(list)
    for r in rows:
        groups[r['cik']].append(r)
    for cik, group in groups.items():
        if len({r['country'] for r in group if r['country']}) > 1:
            raise ValueError(f'Conflicting issuer countries: {cik}')
    return rows


def insert(cur, table, row):
    fields = list(row)
    cur.execute('INSERT INTO '+table+' ('+','.join(fields)+') VALUES ('+
                ','.join(['%s']*len(fields))+')', tuple(row[k] for k in fields))
    return cur.lastrowid


def plan_existing(rows, issuers, securities):
    by_cik = {r['cik']: r for r in issuers if r['cik']}
    by_key = {(r['exchange'], r['current_ticker']): r for r in securities}
    by_id = {r['issuer_id']: r for r in issuers}
    by_isin = defaultdict(list)
    for r in securities:
        if r['isin']:
            by_isin[r['isin']].append(r)
    for r in rows:
        key = r['exchange'], r['symbol']
        existing = by_key.get(key)
        if existing:
            issuer = by_id[existing['issuer_id']]
            if issuer['cik'] != r['cik'] or existing['security_type'] != r['security_type']:
                raise ValueError(f'Existing identity/type conflict: {key}')
            for field in ['isin', 'currency']:
                if existing[field] and r[field] and existing[field] != r[field]:
                    raise ValueError(f'Existing {field} conflict: {key}')
            if existing['status'] != 'active':
                raise ValueError(f'Existing status conflict: {key}')
        for match in by_isin.get(r['isin'], []) if r['isin'] else []:
            if (match['exchange'], match['current_ticker']) != key:
                raise ValueError(f'Existing ISIN under another ticker/exchange: {key}; '
                                 'review rename/listing identity before loading')
    return by_cik, by_key


def load(conn, rows, path):
    cur = conn.cursor(dictionary=True)
    log_id = None
    try:
        cur.execute("SET SESSION time_zone = '+00:00'")
        # A named lock serializes copies of this loader on this MySQL server.
        cur.execute("SELECT GET_LOCK('dsci551_universe_master_loader', 0) AS locked")
        if cur.fetchone()['locked'] != 1:
            raise ValueError('Another master loader is running.')
        conn.commit()
        log_id = insert(cur, 'ingestion_runs', {
            'task_name': 'load_universe_master_v1_1', 'target_table': 'security_master',
            'started_at': utc(), 'status': 'running', 'rows_received': len(rows),
            'input_file': str(path),
        })
        conn.commit()
        conn.start_transaction()
        cur.execute('SELECT * FROM issuer FOR UPDATE')
        issuers = cur.fetchall()
        cur.execute('SELECT * FROM security_master FOR UPDATE')
        securities = cur.fetchall()
        by_cik, by_key = plan_existing(rows, issuers, securities)
        counts = Counter()
        # CIK groups issuers; each exchange/symbol remains an independent security.
        for r in rows:
            issuer = by_cik.get(r['cik'])
            if issuer is None:
                issuer_id = insert(cur, 'issuer', {
                    'cik': r['cik'], 'issuer_name': r['issuer_name'],
                    'country': r['country'] or None, 'sector': r['sector'] or None,
                    'industry': r['industry'] or None,
                })
                issuer = {'issuer_id': issuer_id, 'cik': r['cik']}
                by_cik[r['cik']] = issuer
                counts['issuers_inserted'] += 1
            key = r['exchange'], r['symbol']
            if key in by_key:
                security = by_key[key]
                counts['securities_reused'] += 1
            else:
                security_id = insert(cur, 'security_master', {
                    'issuer_id': issuer['issuer_id'], 'current_ticker': r['symbol'],
                    'isin': r['isin'] or None, 'exchange': r['exchange'],
                    'security_type': r['security_type'], 'currency': r['currency'] or None,
                    'status': 'active', 'ipo_date': None,
                })
                security = {'security_id': security_id, 'issuer_id': issuer['issuer_id']}
                by_key[key] = security
                counts['securities_inserted'] += 1
        # Verify every input identity before committing.
        cur.execute('SELECT * FROM issuer')
        verify_issuers = cur.fetchall()
        cur.execute('SELECT * FROM security_master')
        verify_securities = cur.fetchall()
        _, verified = plan_existing(rows, verify_issuers, verify_securities)
        for r in rows:
            key = r['exchange'], r['symbol']
            if key not in verified or verified[key]['security_id'] != by_key[key]['security_id']:
                raise ValueError(f'Verification failed: {key}')
        cur.execute("UPDATE ingestion_runs SET status='success', completed_at=%s, "
                    'rows_processed=%s WHERE run_id=%s', (utc(), len(rows), log_id))
        conn.commit()
        counts['securities_verified'] = len(rows)
        return dict(counts)
    except BaseException as e:
        conn.rollback()
        if log_id is not None:
            cur.execute("UPDATE ingestion_runs SET status='failed', completed_at=%s, "
                        'error_message=%s WHERE run_id=%s AND status=\'running\'',
                        (utc(), str(e)[:1500], log_id))
            conn.commit()
        raise
    finally:
        try:
            cur.execute("SELECT RELEASE_LOCK('dsci551_universe_master_loader')")
            cur.fetchall()
        finally:
            cur.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--load', action='store_true', help='Connect to MySQL and commit master records')
    p.add_argument('--validate-only', action='store_true', help='Offline validation (default)')
    p.add_argument('--universe', type=Path, default=ROOT/'universe_final_v1_1.csv')
    p.add_argument('--report-dir', type=Path, default=ROOT/'data'/'master_load')
    args = p.parse_args()
    if args.load and args.validate_only:
        p.error('Choose --load or --validate-only, not both.')
    conn = None
    try:
        manifest = json.loads((ROOT/'loader_manifest.json').read_text())
        rows = prepare(args.universe, manifest['universe_sha256'])
        if len(rows) != manifest['securities']:
            raise ValueError('Unexpected universe row count')
        summary = {'mode': 'load' if args.load else 'validate_only',
                   'securities': len(rows), 'issuer_ciks': len({r['cik'] for r in rows}),
                   'exchange_counts': dict(Counter(r['exchange'] for r in rows)),
                   'type_counts': dict(Counter(r['security_type'] for r in rows)),
                   'universe_sha256': manifest['universe_sha256']}
        print('[VALIDATED]', json.dumps(summary, indent=2))
        if args.load:
            import mysql.connector
            host = input('MySQL host [localhost]: ').strip() or 'localhost'
            port = int(input('MySQL port [3306]: ').strip() or '3306')
            user = input('MySQL username [root]: ').strip() or 'root'
            password = getpass.getpass('MySQL password (hidden): ')
            conn = mysql.connector.connect(host=host, port=port, user=user,
                password=password, database=DATABASE, charset='utf8mb4', connection_timeout=10)
            summary['load_counts'] = load(conn, rows, args.universe.resolve())
            print('[COMMITTED]', json.dumps(summary['load_counts']))
        args.report_dir.mkdir(parents=True, exist_ok=True)
        report = args.report_dir / ('master_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
        report.write_text(json.dumps(summary, indent=2), encoding='utf-8')
        print('Report:', report)
        print('No FMP requests were made. Price and financial-statement tables were not changed.')
        return 0
    except (Exception, KeyboardInterrupt) as e:
        print('[STOPPED]', type(e).__name__, str(e))
        print('If COMMITTED appeared, data is saved; otherwise inspect the failed run log. '
              'An interrupted transaction is rolled back; rerunning reuses existing IDs.')
        return 1
    finally:
        if conn is not None:
            conn.close()

if __name__ == '__main__':
    sys.exit(main())
