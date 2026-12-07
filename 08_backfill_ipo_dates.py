"""Backfill NULL IPO dates from existing profile cache. No FMP requests.
Default: offline report only. Use --apply to commit MySQL updates.
Keep the corrected universe CSV and loader_manifest.json next to this script.
"""
import argparse
import csv
import getpass
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATABASE = 'dsci551_project_quant'


def utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def cik(value):
    text = str(value or '').strip()
    if not re.fullmatch(r'[0-9]{1,10}', text) or int(text) == 0:
        raise ValueError('missing_or_invalid_profile_CIK')
    return text.zfill(10)


def assess(row, payload):
    if payload.get('symbol_requested') != row['symbol'] or payload.get('endpoint') != 'profile':
        raise ValueError('cache_request_identity_mismatch')
    data = payload.get('data')
    if payload.get('error') or not isinstance(data, list) or len(data) != 1:
        raise ValueError('profile_error_or_ambiguous')
    p = data[0]
    if p.get('symbol') != row['symbol'] or cik(p.get('cik')) != row['cik']:
        raise ValueError('profile_symbol_or_CIK_mismatch')
    exchange = str(p.get('exchangeShortName') or p.get('exchange') or '').strip().upper()
    exchange = {'NASDAQ GLOBAL SELECT':'NASDAQ', 'NASDAQ GLOBAL MARKET':'NASDAQ',
        'NASDAQ CAPITAL MARKET':'NASDAQ', 'NEW YORK STOCK EXCHANGE':'NYSE',
        'NYSE AMERICAN':'AMEX', 'NYSE MKT':'AMEX'}.get(exchange, exchange)
    if exchange != row['exchange']:
        raise ValueError('profile_exchange_mismatch')
    if p.get('isin') and row['isin'] and p['isin'] != row['isin']:
        raise ValueError('profile_ISIN_mismatch')
    value = p.get('ipoDate')
    if not isinstance(value, str) or not value:
        raise ValueError('profile_IPO_date_missing')
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError('profile_IPO_date_invalid') from None
    if value != day.isoformat() or not date(1800,1,1) <= day <= date.today():
        raise ValueError('profile_IPO_date_out_of_range')
    return day


def read_inputs(csv_path, manifest_path, cache):
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if hashlib.sha256(csv_path.read_bytes()).hexdigest() != manifest['universe_sha256']:
        raise ValueError('Universe checksum mismatch; use the corrected V1.1 CSV.')
    with csv_path.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    if len(rows) != manifest['securities']:
        raise ValueError('Unexpected universe count')
    seen = set()
    audit = []
    for row in rows:
        key = row['exchange'], row['symbol']
        if key in seen:
            raise ValueError('Duplicate security in universe')
        seen.add(key)
        item = {k:row[k] for k in ['symbol','exchange','cik','isin','security_type']}
        item.update(ipo_date='',status='',cache_file='',cache_sha256='',profile_fetched_at_utc='')
        path = cache / (hashlib.sha256(row['symbol'].encode()).hexdigest()+'.json')
        item['cache_file'] = str(path)
        try:
            raw = path.read_bytes()
            item['cache_sha256'] = hashlib.sha256(raw).hexdigest()
            payload = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(payload, dict):
                raise ValueError('invalid_cache_shape')
            item['profile_fetched_at_utc'] = payload.get('fetched_at_utc','')
            item['ipo_date'] = assess(row,payload).isoformat()
            item['status'] = 'ready'
        except FileNotFoundError:
            item['status'] = 'cache_missing'
        except (ValueError, KeyError, TypeError) as e:
            item['status'] = 'skipped:'+str(e)
        audit.append(item)
    return audit


def database_plan(item, security, issuer_cik):
    if security is None:
        raise ValueError('approved_security_missing_in_database:'+item['symbol'])
    if issuer_cik != item['cik'] or security['security_type'] != item['security_type']:
        raise ValueError('database_identity_conflict:'+item['symbol'])
    if security['isin'] and item['isin'] and security['isin'] != item['isin']:
        raise ValueError('database_ISIN_conflict:'+item['symbol'])
    existing = security['ipo_date']
    if existing is not None:
        return 'existing_same' if str(existing) == item['ipo_date'] else 'existing_different_preserved'
    return 'fill_null'


def apply(conn, audit):
    cur = conn.cursor(dictionary=True)
    log_id = None
    try:
        cur.execute("SET SESSION time_zone = '+00:00'")
        cur.execute("SELECT GET_LOCK('dsci551_universe_master_loader', 0) AS locked")
        if cur.fetchone()['locked'] != 1:
            raise ValueError('Another master loader/backfill is running')
        conn.commit()
        cur.execute('INSERT INTO ingestion_runs (task_name,target_table,started_at,status,rows_received) '
                    'VALUES (%s,%s,%s,%s,%s)',
                    ('backfill_ipo_dates_v1','security_master',utc(),'running',len(audit)))
        log_id = cur.lastrowid
        conn.commit()
        conn.start_transaction()
        cur.execute('SELECT * FROM issuer FOR UPDATE')
        issuers = {x['issuer_id']:x for x in cur.fetchall()}
        cur.execute('SELECT * FROM security_master FOR UPDATE')
        securities = {(x['exchange'],x['current_ticker']):x for x in cur.fetchall()}
        plan=[]
        for item in audit:
            if item['status'] != 'ready':
                continue
            s = securities.get((item['exchange'],item['symbol']))
            status = database_plan(item,s,issuers[s['issuer_id']]['cik'] if s else None)
            plan.append((item,s,status))
        updated = 0
        for item,s,status in plan:
            if status == 'fill_null':
                cur.execute('UPDATE security_master SET ipo_date=%s '
                            'WHERE security_id=%s AND ipo_date IS NULL',
                            (date.fromisoformat(item['ipo_date']),s['security_id']))
                if cur.rowcount != 1:
                    raise ValueError('Unexpected update count:'+item['symbol'])
                updated += 1
        cur.execute("UPDATE ingestion_runs SET completed_at=%s,status='success',"
                    'rows_processed=%s,rows_rejected=%s WHERE run_id=%s',
                    (utc(),len(plan),len(audit)-len(plan),log_id))
        conn.commit()
        # Mark applied only after the data commit succeeds.
        for item,s,status in plan:
            item['status'] = 'updated' if status == 'fill_null' else status
        return updated
    except BaseException as error:
        conn.rollback()
        if log_id is not None:
            cur.execute("UPDATE ingestion_runs SET completed_at=%s,status='failed',error_message=%s "
                        "WHERE run_id=%s AND status='running'",(utc(),str(error)[:1500],log_id))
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
    p.add_argument('--apply',action='store_true')
    p.add_argument('--profiles-dir',type=Path,default=BASE/'data'/'universe_review_v2'/'5cbda9f6f07c'/'profiles')
    p.add_argument('--universe',type=Path,default=BASE/'universe_final_v1_1.csv')
    p.add_argument('--manifest',type=Path,default=BASE/'loader_manifest.json')
    p.add_argument('--report-dir',type=Path,default=BASE/'data'/'ipo_backfill')
    args=p.parse_args()
    conn=None
    committed=False
    try:
        if not args.profiles_dir.is_dir():
            raise ValueError('Profile cache folder not found: '+str(args.profiles_dir)+
                             '. Use --profiles-dir to specify the existing profiles folder.')
        audit=read_inputs(args.universe,args.manifest,args.profiles_dir)
        print('[CACHE AUDIT]',json.dumps(dict(Counter(x['status'] for x in audit)),indent=2))
        updated=0
        if args.apply:
            if not any(x['status']=='ready' for x in audit):
                raise ValueError('No valid cached IPO dates; no MySQL changes attempted')
            import mysql.connector
            host=input('MySQL host [localhost]: ').strip() or 'localhost'
            port=int(input('MySQL port [3306]: ').strip() or '3306')
            user=input('MySQL username [root]: ').strip() or 'root'
            password=getpass.getpass('MySQL password (hidden): ')
            conn=mysql.connector.connect(host=host,port=port,user=user,password=password,
                database=DATABASE,charset='utf8mb4',connection_timeout=10)
            updated=apply(conn,audit)
            committed=True
            print('[COMMITTED] IPO dates filled:',updated)
        args.report_dir.mkdir(parents=True,exist_ok=True)
        tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        report=args.report_dir/('ipo_backfill_'+tag+'.json')
        detail=report.with_suffix('.csv')
        with detail.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(audit[0]));w.writeheader();w.writerows(audit)
        report.write_text(json.dumps({'mode':'apply' if args.apply else 'offline_audit',
            'updated':updated,'counts':dict(Counter(x['status'] for x in audit)),
            'details_file':str(detail),'source':'cached FMP profile ipoDate',
            'note':'Vendor-reported IPO date; not independently verified current-listing start date.'},indent=2),encoding='utf-8')
        print('Report:',report)
        print('No FMP requests. Existing non-NULL IPO dates are preserved.')
        return 0
    except (Exception,KeyboardInterrupt) as e:
        print('[STOPPED]',type(e).__name__,str(e))
        print('Data already committed; report writing failed.' if committed else
              'No successful data commit reported. Rerun safely; existing dates are preserved.')
        return 1
    finally:
        if conn is not None:conn.close()

if __name__=='__main__':sys.exit(main())
