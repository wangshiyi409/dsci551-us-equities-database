"""Validate cached prices; --load commits one security per transaction to MySQL."""
import argparse
import csv
import getpass
import json
import sys
from collections import Counter
from datetime import datetime,timezone
from price_schema_v2 import ensure_volume_schema
from prices_common_v2 import (add_arguments,inputs,read_pair,write_json,write_csv,
                           utc,SIDE_FIELDS,VALUE_FIELDS,BASE)


def identity(cur, approved):
    cur.execute('SELECT s.*, i.cik FROM security_master s JOIN issuer i '
                'ON s.issuer_id=i.issuer_id WHERE s.exchange=%s AND s.current_ticker=%s FOR UPDATE',
                (approved['exchange'],approved['symbol']))
    found=cur.fetchall()
    if len(found)!=1:raise ValueError('Missing/ambiguous security in MySQL')
    s=found[0]
    if s['cik']!=approved['cik'] or s['security_type']!=approved['security_type']:
        raise ValueError('MySQL identity/type conflict')
    if s['isin'] and approved['isin'] and s['isin']!=approved['isin']:
        raise ValueError('MySQL ISIN conflict')
    if s['currency'] and approved['currency'] and s['currency']!=approved['currency']:
        raise ValueError('MySQL trading-currency conflict')
    return s['security_id']


def merge(old,new):
    """Update each price convention only from a strictly newer fetch snapshot."""
    if old['source']!='fmp':raise ValueError('Existing non-FMP source needs review')
    out={k:old[k] for k in VALUE_FIELDS}
    skipped=0
    for side,fields in SIDE_FIELDS.items():
        timestamp=side+'_fetched_at'
        incoming=new[timestamp]
        if incoming is None:continue
        previous=old[timestamp]
        if previous is not None and previous>incoming:
            skipped+=1;continue
        if previous==incoming:
            volume_field='volume' if side=='raw' else 'adj_volume'
            other_fields=[k for k in fields if k!=volume_field]
            if any(old[k]!=new[k] for k in other_fields):
                raise ValueError('Different price values with the same source fetch timestamp')
            if old[volume_field] is None and new[volume_field] is not None:
                # V1.1 nulled fractional values; recover from the identical source snapshot.
                out[volume_field]=new[volume_field]
            elif old[volume_field]!=new[volume_field]:
                raise ValueError('Conflicting non-NULL volume with the same source timestamp')
            continue
        for k in fields:out[k]=new[k]
    return out,skipped


def load_security(conn,approved,rows,start,end,input_path):
    cur=conn.cursor(dictionary=True);log_id=None
    try:
        cur.execute('INSERT INTO ingestion_runs '
            '(task_name,target_table,requested_symbols,started_at,status,rows_received,input_file) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s)',
            ('load_price_daily_v2','price_daily',approved['symbol'],utc(),'running',len(rows),str(input_path)))
        log_id=cur.lastrowid;conn.commit();conn.start_transaction()
        security_id=identity(cur,approved)
        cur.execute('SELECT * FROM price_daily WHERE security_id=%s AND trade_date BETWEEN %s AND %s FOR UPDATE',
                    (security_id,start,end))
        existing={r['trade_date']:r for r in cur.fetchall()}
        inserts=[];updates=[];unchanged=0;newer=0;recovered=0
        for r in rows:
            old=existing.get(r['trade_date'])
            if old is None:
                inserts.append(tuple([security_id,r['trade_date']]+[r[k] for k in VALUE_FIELDS]))
            else:
                merged,skipped=merge(old,r);newer+=skipped
                recovered+=sum(old[k] is None and merged[k] is not None for k in ['volume','adj_volume'])
                if all(old[k]==merged[k] for k in VALUE_FIELDS):unchanged+=1
                else:updates.append(tuple([merged[k] for k in VALUE_FIELDS]+[security_id,r['trade_date']]))
        columns=['security_id','trade_date']+VALUE_FIELDS
        insert_sql='INSERT INTO price_daily ('+','.join(columns)+') VALUES ('+','.join(['%s']*len(columns))+')'
        update_sql='UPDATE price_daily SET '+','.join(k+'=%s' for k in VALUE_FIELDS)+' WHERE security_id=%s AND trade_date=%s'
        for batch,sql in [(inserts,insert_sql),(updates,update_sql)]:
            for offset in range(0,len(batch),500):cur.executemany(sql,batch[offset:offset+500])
        # Every source date must exist in the committed candidate transaction.
        cur.execute('SELECT trade_date FROM price_daily WHERE security_id=%s AND trade_date BETWEEN %s AND %s',
                    (security_id,start,end))
        actual={r['trade_date'] for r in cur.fetchall()}
        if not {r['trade_date'] for r in rows}<=actual:raise ValueError('Post-write coverage verification failed')
        cur.execute("UPDATE ingestion_runs SET status='success',completed_at=%s,rows_processed=%s WHERE run_id=%s",
                    (utc(),len(rows),log_id))
        conn.commit()
        return {'security_id':security_id,'inserted':len(inserts),'updated':len(updates),
                'unchanged':unchanged,'newer_endpoint_sides_preserved':newer,'verified_input_rows':len(rows),'volume_nulls_recovered':recovered}
    except BaseException as e:
        conn.rollback()
        if log_id is not None:
            cur.execute("UPDATE ingestion_runs SET status='failed',completed_at=%s,error_message=%s "
                        "WHERE run_id=%s AND status='running'",(utc(),str(e)[:1500],log_id))
            conn.commit()
        raise
    finally:cur.close()


def main():
    p=argparse.ArgumentParser(description=__doc__);add_arguments(p)
    p.add_argument('--load',action='store_true',help='Write MySQL; default is offline validation')
    p.add_argument('--migrate-volume-schema',action='store_true',help='Back up existing price table and convert two volume columns; requires --load')
    p.add_argument('--hold-symbols',default='',help='Comma-separated selected securities explicitly deferred for review; no source or DB deletion')
    p.add_argument('--diagnostics-dir',type=__import__('pathlib').Path,default=BASE/'data'/'prices_v1'/'diagnostics')
    p.set_defaults(report_dir=BASE/'data'/'prices_v2'/'reports')
    args=p.parse_args()
    if args.migrate_volume_schema and not args.load:p.error('--migrate-volume-schema requires --load')
    conn=None;locked=False;results=[];qa_event_count=0;code=0;stop_reason='';schema_status=None
    try:
        rows,start,end,universe_hash=inputs(args)
        held_symbols={s.strip() for s in args.hold_symbols.split(',') if s.strip()}
        outside=held_symbols-{r['symbol'] for r in rows}
        if outside:raise ValueError('Requested hold is outside selection: '+','.join(sorted(outside)))
        args.report_dir.mkdir(parents=True,exist_ok=True)
        tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        if args.load:
            import mysql.connector
            host=input('MySQL host [localhost]: ').strip() or 'localhost'
            port=int(input('MySQL port [3306]: ').strip() or '3306')
            user=input('MySQL username [root]: ').strip() or 'root'
            password=getpass.getpass('MySQL password (hidden): ')
            conn=mysql.connector.connect(host=host,port=port,user=user,password=password,
                database='dsci551_project_quant',charset='utf8mb4',connection_timeout=10)
            cur=conn.cursor();cur.execute("SET SESSION time_zone = '+00:00'")
            cur.execute("SELECT GET_LOCK('dsci551_price_daily_loader', 0)")
            locked=cur.fetchone()[0]==1;conn.commit();cur.close()
            if not locked:raise ValueError('Another daily-price loader is running')
            schema_status=ensure_volume_schema(conn,args.migrate_volume_schema,args.report_dir/('backup_'+tag))
        journal=args.report_dir/('load_v2_'+tag+'.jsonl')
        qa_path=args.report_dir/('quality_events_'+tag+'.csv')
        qa_fields=['symbol','side','trade_date','issue','action','source_value','record_json','response_file','response_sha256']
        with journal.open('a',encoding='utf-8') as log,qa_path.open('w',encoding='utf-8-sig',newline='') as qa_file:
            qa_writer=csv.DictWriter(qa_file,fieldnames=qa_fields);qa_writer.writeheader()
            for index,approved in enumerate(rows,1):
                symbol=approved['symbol'];result={'symbol':symbol,'exchange':approved['exchange']}
                try:
                    if symbol in held_symbols:raise ValueError('EXPLICIT_PRICE_HOLD:'+symbol+': deferred for review; no price imports')
                    prepared,coverage=read_pair(args.cache_dir,symbol,start,end,args.diagnostics_dir)
                    events=coverage.pop('qa_events',[])
                    qa_writer.writerows(events);qa_file.flush();qa_event_count+=len(events)
                    result.update(coverage)
                    if not prepared:result['status']='empty_or_held'
                    elif args.load:
                        counts=load_security(conn,approved,prepared,start,end,args.cache_dir)
                        result.update(counts,status='committed')
                    else:result['status']='validated'
                except FileNotFoundError as e:result.update(status='missing_cache',error=str(e))
                except (ValueError,KeyError,TypeError,ArithmeticError) as e:
                    status='held_identity' if str(e).startswith(('USDE_PRICE_IDENTITY_HOLD','EXPLICIT_PRICE_HOLD')) else 'failed'
                    result.update(status=status,error=type(e).__name__+': '+str(e))
                results.append(result);log.write(json.dumps(result,default=str)+'\n');log.flush()
                if index<=4 or index%25==0 or result.get('quarantined_price_sides',0) or result['status'] in {'failed','missing_cache','held_identity'}:
                    print(f"[{'LOAD' if args.load else 'CHECK'}] {index}/{len(rows)} {symbol}: {result['status']}; "
                          f"ready={result.get('rows_ready',0)} inserted={result.get('inserted',0)} updated={result.get('updated',0)} fractional_volumes_preserved={result.get('decimal_volume_count',0)} quarantined_price_sides={result.get('quarantined_price_sides',0)}",flush=True)
        if any(x['status'] in {'failed','missing_cache','empty_or_held'} for x in results):code=2
    except (Exception,KeyboardInterrupt) as e:
        stop_reason=type(e).__name__+': '+str(e)
        print('[STOPPED]',stop_reason);code=1
    finally:
        if conn is not None:
            try:
                conn.rollback()
                if locked:
                    cur=conn.cursor();cur.execute("SELECT RELEASE_LOCK('dsci551_price_daily_loader')");cur.fetchall();cur.close()
            finally:conn.close()
        if 'tag' in locals():
            totals={k:sum(r.get(k,0) for r in results) for k in ['rows_ready','inserted','updated','unchanged','verified_input_rows',
                    'history_rows_held','raw_only_dates','adjusted_only_dates','rounded_values','missing_volumes','decimal_volume_count','invalid_volume_count','quarantined_price_sides','volume_nulls_recovered']}
            summary={'mode':'load' if args.load else 'validate_only','from':str(start),'to':str(end),
                'selected_securities':len(rows),'processed_securities':len(results),
                'status_counts':dict(Counter(r['status'] for r in results)),'totals':totals,
                'universe_sha256':universe_hash,'exit_code':code,'stop_reason':stop_reason,
                'version':'2.1','schema_status':schema_status,'explicit_hold_symbols':sorted(held_symbols),
                'quality_events_file':str(args.report_dir/('quality_events_'+tag+'.csv')),'quality_events_count':qa_event_count,
                'note':'Per-security commits; USDE held. Source volumes preserved without assuming unadjusted units. Review quarantine and coverage reports; existing rows outside incoming dates are not deleted.'}
            path=args.report_dir/('load_v2_'+tag+'.json');write_json(path,summary);write_csv(path.with_suffix('.csv'),results)
            print('Summary:',path)
            print('Quality events:',qa_event_count,'; fractional volumes preserved as DECIMAL; invalid prices quarantined by endpoint/date.')
        print('No FMP requests were made. Previously committed securities remain saved if a later security fails.')
    return code

if __name__=='__main__':sys.exit(main())
