"""FMP statements -> immutable JSON cache -> validation -> existing MySQL tables.
Standalone, stdlib except mysql-connector-python for the load command.
Commands: download / check / load, each with --symbols AAPL,NVDA or --all.
"""
import argparse
import csv
import getpass
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from contextlib import contextmanager
from datetime import date,datetime,timezone,timedelta
from decimal import Decimal,InvalidOperation,ROUND_HALF_EVEN,localcontext
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode
from urllib.request import Request,urlopen

BASE=Path(__file__).resolve().parent
UNIVERSE_SHA256='e7672442ccdd93a2f40a61bab093abde7fb7d918671302fd348bb46031e1881d'
VERSION='financials-v1.1'
CACHE_VERSION='financials-v1'  # Keep existing cache keys and response metadata.
MISSING_CIK_IDENTITIES={
 ('ASML','0000937966'):{
  'reported_currency':'EUR',
  'evidence_url':'https://www.sec.gov/Archives/edgar/data/937966/000162828026011378/0001628280-26-011378-index.htm',
  'financial_evidence_url':'https://www.sec.gov/Archives/edgar/data/937966/000162828026011378/asml-20251231.htm'}
}

DATASETS={
 'income':('income-statement','fundamentals_income_statement',{
  'revenue':'revenue','cost_of_revenue':'costOfRevenue','gross_profit':'grossProfit',
  'operating_income':'operatingIncome','net_income':'netIncome','eps_diluted':'epsDiluted',
  'weighted_average_shs_out':'weightedAverageShsOut','weighted_average_shs_out_dil':'weightedAverageShsOutDil'}),
 'balance':('balance-sheet-statement','fundamentals_balance_sheet',{
  'cash_and_cash_equivalents':'cashAndCashEquivalents','total_current_assets':'totalCurrentAssets',
  'total_assets':'totalAssets','total_current_liabilities':'totalCurrentLiabilities','total_debt':'totalDebt',
  'total_liabilities':'totalLiabilities','total_stockholders_equity':'totalStockholdersEquity',
  'total_equity':'totalEquity','total_liabilities_and_total_equity':'totalLiabilitiesAndTotalEquity'}),
 'cashflow':('cash-flow-statement','fundamentals_cash_flow',{
  'net_income':'netIncome','operating_cash_flow':'operatingCashFlow','capital_expenditure':'capitalExpenditure',
  'free_cash_flow':'freeCashFlow','investing_cash_flow':'netCashProvidedByInvestingActivities',
  'financing_cash_flow':'netCashProvidedByFinancingActivities','net_change_in_cash':'netChangeInCash',
  'cash_at_beginning_of_period':'cashAtBeginningOfPeriod','cash_at_end_of_period':'cashAtEndOfPeriod'})}
PERIOD_LIMITS={'annual':10,'quarter':40}
META_FIELDS=['fiscal_year','period','period_end_date','reported_currency','filing_date','accepted_date']
EVENT_FIELDS=['cik','symbol','dataset','request_period','period_end_date','fiscal_year','period','issue','action','field','source_value','record_json','cache_file','cache_sha256','identity_evidence_url']


def utc():return datetime.now(timezone.utc).replace(tzinfo=None)
def stamp():return datetime.now(timezone.utc).isoformat()
def read_json(p):return json.loads(p.read_text(encoding='utf-8-sig'),parse_float=Decimal)
def atomic_text(p,text):
 p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix(p.suffix+'.tmp');tmp.write_text(text,encoding='utf-8');os.replace(tmp,p)
def save_json(p,obj):atomic_text(p,json.dumps(obj,indent=2,ensure_ascii=False,default=str))
def save_csv(p,rows):
 p.parent.mkdir(parents=True,exist_ok=True)
 fields=list(dict.fromkeys(k for r in rows for k in r)) or ['status']
 with p.open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)


@contextmanager
def file_lock(path):
 path.parent.mkdir(parents=True,exist_ok=True)
 with path.open('a+b') as f:
  f.seek(0);f.write(b'0');f.flush();f.seek(0)
  if os.name=='nt':
   import msvcrt
   msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
  else:
   import fcntl
   fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
  try:yield
  finally:
   f.seek(0)
   if os.name=='nt':msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
   else:fcntl.flock(f.fileno(),fcntl.LOCK_UN)


def normalize_cik(value):
 s=str(value or '').strip()
 if not re.fullmatch('[0-9]{1,10}',s) or int(s)==0:raise ValueError('missing_or_invalid_CIK')
 return s.zfill(10)


def issuer_queue(args):
 raw=args.universe.read_bytes()
 if hashlib.sha256(raw).hexdigest()!=UNIVERSE_SHA256:raise ValueError('Corrected universe CSV checksum mismatch')
 with args.universe.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
 groups=defaultdict(list);lookup={}
 for r in rows:
  normalize_cik(r['cik']);groups[r['cik']].append(r);lookup[r['symbol']]=r
 if len(rows)!=5083 or len(groups)!=5061:raise ValueError('Unexpected universe cardinality')
 selected=set(groups)
 if not args.all:
  requested={x.strip() for x in args.symbols.split(',') if x.strip()}
  if not requested or requested-lookup.keys():raise ValueError('Unknown/empty selected symbols: '+str(sorted(requested-lookup.keys())))
  selected={lookup[s]['cik'] for s in requested}
 held={'USDE'}|{x.strip() for x in args.hold_symbols.split(',') if x.strip()}
 if held-lookup.keys():raise ValueError('Unknown hold symbols')
 queue=[]
 for cik in sorted(selected):
  members=sorted(groups[cik],key=lambda r:r['symbol'])
  chosen=members[0]
  queue.append({'cik':cik,'symbol':chosen['symbol'],'exchange':chosen['exchange'],
   'security_type':chosen['security_type'],'isin':chosen['isin'],
   'issuer_name':chosen['issuer_name'],'alias_symbols':','.join(r['symbol'] for r in members),
   'held':any(r['symbol'] in held for r in members)})
 return queue


def task_meta(issuer,dataset,period,start,end):
 return {'version':CACHE_VERSION,'issuer_cik':issuer['cik'],'endpoint':DATASETS[dataset][0],
  'parameters':{'symbol':issuer['symbol'],'period':period,'limit':PERIOD_LIMITS[period]},
  'scope':{'period_end_from':str(start),'period_end_to':str(end)}}

def task_path(root,meta):
 token=json.dumps(meta,sort_keys=True,separators=(',',':'))
 return root/(hashlib.sha256(token.encode()).hexdigest()+'.json')

def cached_payload(root,meta):
 p=task_path(root,meta);data=read_json(p)
 if not isinstance(data,dict) or any(data.get(k)!=v for k,v in meta.items()):raise ValueError('Cache metadata mismatch: '+str(p))
 fetched=datetime.fromisoformat(data['fetched_at_utc'].replace('Z','+00:00'))
 if fetched.tzinfo is None:raise ValueError('Fetch timestamp lacks timezone')
 if not isinstance(data.get('data'),list):raise ValueError('Cache is not a statement array')
 return data,p,fetched.astimezone(timezone.utc).replace(tzinfo=None)


class Halt(Exception):pass
class Client:
 def __init__(self,key,rpm):self.key=key;self.interval=60/rpm;self.next=0;self.lock=threading.Lock();self.stop=threading.Event();self.requests=0
 def acquire(self):
  with self.lock:
   now=time.monotonic();slot=max(now,self.next);self.next=slot+self.interval
  if self.stop.wait(max(0,slot-now)):raise Halt('Download stopped')
 def fetch(self,meta,root):
  url='https://financialmodelingprep.com/stable/'+meta['endpoint']+'?'+urlencode({**meta['parameters'],'apikey':self.key})
  for attempt in range(4):
   self.acquire()
   with self.lock:self.requests+=1
   try:
    with urlopen(Request(url,headers={'User-Agent':'DSCI551-Financials/1'}),timeout=45) as response:raw=response.read().decode('utf-8-sig')
    array=json.loads(raw,parse_float=Decimal)
    if not isinstance(array,list):raise Halt('FMP returned an error/object; check key, plan and endpoint access. Response body not logged.')
    # Preserve original numeric literals BEFORE any financial/identity validation.
    header={**meta,'fetched_at_utc':stamp()}
    body=json.dumps(header,ensure_ascii=False)[:-1]+', "data":'+raw+'}'
    p=task_path(root,meta)
    if p.exists():
     previous=p.read_bytes();digest=hashlib.sha256(previous).hexdigest()
     archive=root/'archive'/(p.stem+'_'+digest+'.json')
     if not archive.exists():atomic_text(archive,previous.decode('utf-8-sig'))
    atomic_text(p,body)
    return len(array),p
   except HTTPError as e:
    status=e.code;retry=e.headers.get('Retry-After','');e.close()
    if status in {401,402,403}:raise Halt(f'FMP HTTP {status}: check API key/plan; further work stopped') from None
    if status not in {429,500,502,503,504} or attempt==3:
     if status==429:raise Halt('Repeated HTTP 429; resume later with lower --rpm') from None
     raise ValueError(f'HTTP {status}') from None
    delay=max(2**(attempt+1),int(retry) if retry.isdigit() else 0)
    if delay>60:raise Halt('Server requested long Retry-After; resume later') from None
    if self.stop.wait(delay):raise Halt('Download stopped')
   except (URLError,TimeoutError,OSError):
    if attempt==3:raise ValueError('Network failure after retries') from None
    if self.stop.wait(2**(attempt+1)):raise Halt('Download stopped')


def download(args,queue,start,end,tag):
 results=[];pending=[];total=0;stop_reason='';client=None;code=0
 journal=args.report_dir/('download_financials_'+tag+'.jsonl')
 with file_lock(args.cache_dir/'download.lock'),journal.open('a',encoding='utf-8') as log:
  def record(row):
   results.append(row);log.write(json.dumps(row,default=str)+'\n');log.flush()
   if len(results)<=6 or len(results)%100==0 or row['status']=='failed':
    print(f"[DOWNLOAD] {len(results)}/{total} {row['symbol']} {row.get('dataset','')} {row.get('period','')}: {row['status']}; records={row.get('records',0)}",flush=True)
  for issuer in queue:
   if issuer['held']:continue
   for ds in DATASETS:
    for period in PERIOD_LIMITS:
     meta=task_meta(issuer,ds,period,start,end)
     row={'cik':issuer['cik'],'symbol':issuer['symbol'],'dataset':ds,'period':period}
     total+=1
     try:
      if args.refresh:raise FileNotFoundError()
      payload,p,_=cached_payload(args.cache_dir,meta)
      results.append({**row,'status':'cached','records':len(payload['data']),'cache_file':str(p)})
     except (FileNotFoundError,ValueError,KeyError,TypeError):pending.append((row,meta))
  for r in results:log.write(json.dumps(r)+'\n')
  log.flush()
  print(f'Issuer groups={len(queue)}; held={sum(i["held"] for i in queue)}; tasks={total}; cached={len(results)}; pending={len(pending)}',flush=True)
  if args.max_new_tasks is not None:pending=pending[:args.max_new_tasks]
  if pending:
   key=getpass.getpass('FMP API key (hidden): ').strip()
   if not key:raise Halt('Missing API key')
   client=Client(key,args.rpm);pool=ThreadPoolExecutor(max_workers=args.workers);active={};iterator=iter(pending)
   def fill():
    while len(active)<2*args.workers:
     try:row,meta=next(iterator)
     except StopIteration:return
     active[pool.submit(client.fetch,meta,args.cache_dir)]=row
   try:
    fill()
    while active:
     done,_=wait(active,return_when=FIRST_COMPLETED)
     for future in done:
      row=active.pop(future)
      try:
       count,p=future.result();record({**row,'status':'downloaded' if count else 'downloaded_empty','records':count,'cache_file':str(p)})
      except Halt:raise
      except Exception as e:record({**row,'status':'failed','error':type(e).__name__+': '+str(e)});code=2
     fill()
   except (Exception,KeyboardInterrupt) as e:
    stop_reason=type(e).__name__+': '+str(e);client.stop.set();code=1
   finally:
    for future in active:future.cancel()
    pool.shutdown(wait=True,cancel_futures=True)
  remaining=total-len(results)
  if remaining and not code:code=2;stop_reason='New-task cap reached; resume the same command'
  summary={'phase':'download','planned_tasks':total,'reported_tasks':len(results),'remaining_or_unreported_tasks':remaining,
   'counts':dict(Counter(r['status'] for r in results)),'http_requests_this_run':client.requests if client else 0,
   'held_issuers':sum(i['held'] for i in queue),'exit_code':code,'stop_reason':stop_reason}
  p=args.report_dir/('download_financials_'+tag+'.json');save_json(p,summary);save_csv(p.with_suffix('.csv'),results)
  print('Summary:',p)
  if stop_reason:print('[STOPPED]',stop_reason)
 return code


def financial_number(value,column):
 if value is None:return None,False
 if isinstance(value,bool):raise ValueError('Boolean in numeric field')
 try:n=Decimal(str(value))
 except (InvalidOperation,ValueError,TypeError):raise ValueError('Nonnumeric statement value') from None
 precision,scale=(28,10) if column=='eps_diluted' else (38,6)
 if not n.is_finite() or n.copy_abs()>=Decimal(10)**(precision-scale):raise ValueError('Statement value outside DECIMAL range')
 with localcontext() as ctx:
  ctx.prec=80;q=n.quantize(Decimal(10)**(-scale),rounding=ROUND_HALF_EVEN)
 if q.copy_abs()>=Decimal(10)**(precision-scale):raise ValueError('Rounded statement value overflows')
 return q,q!=n


def transform(payload,issuer,dataset,request_period,start,end,fetched):
 mapping=DATASETS[dataset][2];events=[];groups=defaultdict(list);outside=0
 def event(record,issue,action,field='',value=''):
  record=record if isinstance(record,dict) else {'record':record}
  events.append({'cik':issuer['cik'],'symbol':issuer['symbol'],'dataset':dataset,'request_period':request_period,
   'period_end_date':str(record.get('date','')),'fiscal_year':str(record.get('fiscalYear','')),'period':str(record.get('period','')),
   'issue':issue,'action':action,'field':field,'source_value':str(value),'record_json':json.dumps(record,ensure_ascii=False,default=str)})
 records=payload['data']
 observed_dates=[]
 for record in records:
  try:
   if not isinstance(record,dict):raise ValueError('record_not_object')
   end_date=date.fromisoformat(record['date']);observed_dates.append(end_date)
   if not start<=end_date<=end:outside+=1;continue
   if record.get('symbol')!=issuer['symbol']:raise ValueError('statement_symbol_mismatch')
   source_cik=record.get('cik')
   placeholder=source_cik is None or (isinstance(source_cik,(str,int)) and not isinstance(source_cik,bool) and re.fullmatch('0*',str(source_cik).strip()) is not None)
   if placeholder:
    verified=MISSING_CIK_IDENTITIES.get((issuer['symbol'],issuer['cik']))
    if not verified or record.get('reportedCurrency')!=verified['reported_currency']:
     raise ValueError('missing_or_invalid_CIK')
    event(record,'source_CIK_missing_verified_issuer_mapping','accepted_with_documented_identity','cik',source_cik)
    events[-1]['identity_evidence_url']=verified['evidence_url']
   elif normalize_cik(source_cik)!=issuer['cik']:
    raise ValueError('statement_symbol_or_CIK_mismatch')
   year_text=str(record.get('fiscalYear',''))
   if not re.fullmatch('[0-9]{4}',year_text) or not 1900<=int(year_text)<=end.year+2:raise ValueError('invalid_fiscal_year')
   period=record.get('period')
   if period not in ({'FY'} if request_period=='annual' else {'Q1','Q2','Q3','Q4'}):raise ValueError('unexpected_fiscal_period')
   currency=record.get('reportedCurrency')
   if not isinstance(currency,str) or not re.fullmatch('[A-Z]{3}',currency):raise ValueError('missing_or_invalid_reported_currency')
   filing=None
   if record.get('filingDate'):
    try:filing=date.fromisoformat(record['filingDate'])
    except (ValueError,TypeError):event(record,'invalid_filing_date','NULL_metadata','filingDate',record['filingDate'])
   accepted=None
   if record.get('acceptedDate'):
    try:
     accepted=datetime.fromisoformat(record['acceptedDate'])
     if accepted.tzinfo is not None:raise ValueError('Timezone requires review')
    except (ValueError,TypeError):
     accepted=None;event(record,'invalid_or_zoned_accepted_date','NULL_metadata','acceptedDate',record['acceptedDate'])
   if filing and filing>fetched.date()+timedelta(days=1):raise ValueError('future_filing_date_relative_to_fetch')
   if accepted and accepted.date()>fetched.date()+timedelta(days=1):raise ValueError('future_accepted_date_relative_to_fetch')
   if filing and filing<end_date:raise ValueError('filing_date_precedes_period_end')
   if accepted and accepted.date()<end_date:raise ValueError('accepted_date_precedes_period_end')
   out={'fiscal_year':int(year_text),'period':period,'period_end_date':end_date,'reported_currency':currency,
        'filing_date':filing,'accepted_date':accepted}
   for column,source_field in mapping.items():
    if source_field not in record:event(record,'missing_source_field','NULL_metric',source_field)
    try:out[column],rounded=financial_number(record.get(source_field),column)
    except ValueError as e:
     out[column]=None;event(record,str(e),'NULL_metric',source_field,record.get(source_field))
    else:
     if rounded:event(record,'decimal_precision_normalized','explicit_half_even_rounding',source_field,record[source_field])
   if not any(out[c] is not None for c in mapping):raise ValueError('all_selected_metrics_missing')
   out.update(source='fmp',fetched_at=fetched)
   groups[(out['fiscal_year'],out['period'])].append((out,record))
  except (ValueError,KeyError,TypeError,ArithmeticError) as e:event(record,str(e),'quarantine_record')
 output=[]
 for key,versions in groups.items():
  if len({(r['period_end_date'],r['reported_currency']) for r,_ in versions})!=1:
   for _,raw in versions:event(raw,'same_key_date_or_currency_conflict','quarantine_record')
   continue
  def rank(item):
   row,_=item
   filing_day=row['filing_date'] or (row['accepted_date'].date() if row['accepted_date'] else date.min)
   return (filing_day,row['accepted_date'] or datetime.combine(filing_day,datetime.min.time()))
  versions.sort(key=rank,reverse=True);best,raw=versions[0]
  tied=[row for row,original in versions if rank((row,original))==rank((best,raw))]
  if any(row!=best for row in tied):
   for _,original in versions:event(original,'ambiguous_same_revision_values','quarantine_record')
   continue
  if len(versions)>1:event(raw,'duplicate_or_older_revision','selected_latest_disclosure',value=len(versions))
  if dataset=='balance' and best['total_assets'] is not None and best['total_liabilities_and_total_equity'] is not None:
   if abs(best['total_assets']-best['total_liabilities_and_total_equity'])>max(Decimal(1),abs(best['total_assets'])*Decimal('0.000001')):
    event(raw,'balance_sheet_reconciliation_difference','review_values_preserved')
  if dataset=='cashflow' and all(best[c] is not None for c in ['operating_cash_flow','capital_expenditure','free_cash_flow']):
   if abs(best['operating_cash_flow']+best['capital_expenditure']-best['free_cash_flow'])>max(Decimal(1),abs(best['operating_cash_flow'])*Decimal('0.000001')):
    event(raw,'cashflow_identity_difference','review_values_preserved')
  output.append(best)
 if len(records)>=PERIOD_LIMITS[request_period] and observed_dates and min(observed_dates)>start:
  event({},'request_limit_may_truncate_target_history','review_coverage')
 return sorted(output,key=lambda r:(r['period_end_date'],r['period'])),events,{'source_records':len(records),'outside_window':outside,
  'retained_records':len(output),'quarantined_records':sum(e['action']=='quarantine_record' for e in events),
  'empty_source':int(not records),'missing_numeric_values':sum(r[c] is None for r in output for c in mapping),
  'missing_filing_dates':sum(r['filing_date'] is None for r in output),'missing_accepted_dates':sum(r['accepted_date'] is None for r in output)}


def prepare_issuer(args,issuer,start,end):
 prepared={ds:[] for ds in DATASETS};events=[];details=[]
 for dataset in DATASETS:
  for period in PERIOD_LIMITS:
   meta=task_meta(issuer,dataset,period,start,end)
   payload,path,fetched=cached_payload(args.cache_dir,meta)
   digest=hashlib.sha256(path.read_bytes()).hexdigest()
   rows,issues,stats=transform(payload,issuer,dataset,period,start,end,fetched)
   prepared[dataset].extend(rows)
   for e in issues:e.update(cache_file=str(path),cache_sha256=digest)
   events.extend(issues)
   details.append({'cik':issuer['cik'],'symbol':issuer['symbol'],'dataset':dataset,'request_period':period,
    'cache_file':str(path),'cache_sha256':digest,**stats,
    'first_date':str(min(r['period_end_date'] for r in rows)) if rows else '',
    'last_date':str(max(r['period_end_date'] for r in rows)) if rows else '',
    'reported_currencies':','.join(sorted({r['reported_currency'] for r in rows}))})
 # Cross-statement differences are evidence for review, never arithmetic repairs.
 by_key={ds:{(r['fiscal_year'],r['period']):r for r in rows} for ds,rows in prepared.items()}
 for key in set().union(*(set(x) for x in by_key.values())):
  rows={ds:m[key] for ds,m in by_key.items() if key in m}
  if len(rows)<3:continue
  if len({(r['period_end_date'],r['reported_currency']) for r in rows.values()})>1:
   events.append({'cik':issuer['cik'],'symbol':issuer['symbol'],'dataset':'cross_statement','fiscal_year':key[0],'period':key[1],
    'issue':'cross_statement_date_or_currency_difference','action':'review_values_preserved'})
  income,cash=rows['income'].get('net_income'),rows['cashflow'].get('net_income')
  if income is not None and cash is not None and abs(income-cash)>max(Decimal(1),abs(income)*Decimal('0.000001')):
   events.append({'cik':issuer['cik'],'symbol':issuer['symbol'],'dataset':'cross_statement','fiscal_year':key[0],'period':key[1],
    'issue':'net_income_difference_check_period_basis_and_attribution','action':'review_values_preserved',
    'field':'income_net_income vs cashflow_net_income','source_value':str(income)+' vs '+str(cash),
    'record_json':json.dumps({'income':rows['income'],'cashflow':rows['cashflow']},ensure_ascii=False,default=str)})
 return prepared,events,details


def insert(cur,table,row):
 fields=list(row);cur.execute('INSERT INTO '+table+' ('+','.join(fields)+') VALUES ('+','.join(['%s']*len(fields))+')',tuple(row[k] for k in fields));return cur.lastrowid


def load_issuer(conn,issuer,prepared,input_path):
 cur=conn.cursor(dictionary=True);run_id=None;total=sum(map(len,prepared.values()))
 try:
  run_id=insert(cur,'ingestion_runs',{'task_name':'load_financials_v1','requested_symbols':issuer['symbol'],'started_at':utc(),
   'status':'running','rows_received':total,'input_file':str(input_path)})
  conn.commit();conn.start_transaction()
  cur.execute('SELECT issuer_id FROM issuer WHERE cik=%s FOR UPDATE',(issuer['cik'],));found=cur.fetchall()
  if len(found)!=1:raise ValueError('Issuer missing/ambiguous in MySQL')
  issuer_id=found[0]['issuer_id']
  cur.execute('SELECT issuer_id,isin,security_type FROM security_master WHERE exchange=%s AND current_ticker=%s FOR UPDATE',
   (issuer['exchange'],issuer['symbol']));found=cur.fetchall()
  if len(found)!=1 or found[0]['issuer_id']!=issuer_id or found[0]['security_type']!=issuer['security_type']:
   raise ValueError('MySQL security/issuer identity conflict')
  if issuer['isin'] and found[0]['isin'] and issuer['isin']!=found[0]['isin']:raise ValueError('MySQL security ISIN conflict')
  counts=Counter()
  for dataset,records in prepared.items():
   table=DATASETS[dataset][1]
   for source in records:
    row={'issuer_id':issuer_id,**source};key=(issuer_id,row['fiscal_year'],row['period'])
    cur.execute('SELECT * FROM '+table+' WHERE issuer_id=%s AND fiscal_year=%s AND period=%s FOR UPDATE',key)
    matches=cur.fetchall()
    if not matches:insert(cur,table,row);counts['inserted']+=1;continue
    old=matches[0]
    if old['source']!='fmp':raise ValueError('Existing financial source is not FMP')
    if old['period_end_date']!=row['period_end_date'] or (old['reported_currency'] and old['reported_currency']!=row['reported_currency']):
     raise ValueError('Existing financial date/currency conflict; no automatic overwrite')
    if old['fetched_at']>row['fetched_at'] or any(old[k] and row[k] and old[k]>row[k] for k in ['filing_date','accepted_date']):
     counts['newer_existing_preserved']+=1;continue
    if all(old[k]==v for k,v in row.items()):counts['unchanged']+=1;continue
    if old['fetched_at']==row['fetched_at']:raise ValueError('Conflicting same-fetch financial values')
    fields=[k for k in row if k!='issuer_id']
    cur.execute('UPDATE '+table+' SET '+','.join(k+'=%s' for k in fields)+' WHERE issuer_id=%s AND fiscal_year=%s AND period=%s',
     tuple(row[k] for k in fields)+key);counts['updated']+=1
  # Verify fiscal keys/date/currency inside the same transaction before commit.
  for dataset,records in prepared.items():
   table=DATASETS[dataset][1]
   cur.execute('SELECT fiscal_year,period,period_end_date,reported_currency FROM '+table+' WHERE issuer_id=%s',(issuer_id,))
   actual={(r['fiscal_year'],r['period']):r for r in cur.fetchall()}
   for row in records:
    saved=actual.get((row['fiscal_year'],row['period']))
    if not saved or saved['period_end_date']!=row['period_end_date'] or (saved['reported_currency'] and saved['reported_currency']!=row['reported_currency']):
     raise ValueError('Post-write fiscal identity verification failed')
  cur.execute("UPDATE ingestion_runs SET status='success',completed_at=%s,rows_processed=%s WHERE run_id=%s",(utc(),total,run_id))
  conn.commit();return {'issuer_id':issuer_id,'input_records_processed':total,**dict(counts)}
 except BaseException as e:
  conn.rollback()
  if run_id is not None:
   cur.execute("UPDATE ingestion_runs SET status='failed',completed_at=%s,error_message=%s WHERE run_id=%s AND status='running'",(utc(),str(e)[:1500],run_id));conn.commit()
  raise
 finally:cur.close()


def check_or_load(args,queue,start,end,tag):
 conn=None;locked=False;results=[];details=[];counts=Counter();code=0;stop_reason=''
 quality=args.report_dir/('financial_quality_'+tag+'.csv')
 try:
  if args.command=='load':
   import mysql.connector
   host=input('MySQL host [localhost]: ').strip() or 'localhost';port=int(input('MySQL port [3306]: ').strip() or '3306')
   user=input('MySQL username [root]: ').strip() or 'root';password=getpass.getpass('MySQL password (hidden): ')
   conn=mysql.connector.connect(host=host,port=port,user=user,password=password,database='dsci551_project_quant',charset='utf8mb4',connection_timeout=10)
   cur=conn.cursor();cur.execute("SET SESSION time_zone = '+00:00'");cur.execute("SELECT GET_LOCK('dsci551_financial_loader',0)");locked=cur.fetchone()[0]==1;conn.commit();cur.close()
   if not locked:raise ValueError('Another financial loader is running')
  with quality.open('w',encoding='utf-8-sig',newline='') as qf,(args.report_dir/('financial_'+args.command+'_'+tag+'.jsonl')).open('a',encoding='utf-8') as journal:
   writer=csv.DictWriter(qf,fieldnames=EVENT_FIELDS);writer.writeheader()
   for index,issuer in enumerate(queue,1):
    result={'cik':issuer['cik'],'symbol':issuer['symbol'],'alias_symbols':issuer['alias_symbols']}
    try:
     if issuer['held']:result['status']='held_identity'
     else:
      prepared,events,info=prepare_issuer(args,issuer,start,end)
      writer.writerows(events);qf.flush();details.extend(info)
      for event in events:
       counts[event['action']]+=1
       if event['issue']=='net_income_difference_check_period_basis_and_attribution':
        print('[REVIEW]',issuer['symbol'],'FY'+str(event['fiscal_year']),event['period'],event['field']+':',event['source_value'],'; source values preserved',flush=True)
      total=sum(map(len,prepared.values()))
      result.update(records_ready=total,empty_endpoints=sum(r['empty_source'] for r in info),
       quarantined_records=sum(r['quarantined_records'] for r in info),quality_events=len(events))
      if not total:result['status']='no_usable_records'
      elif args.command=='load':result.update(load_issuer(conn,issuer,prepared,args.cache_dir),status='committed')
      else:result['status']='validated'
    except FileNotFoundError as e:result.update(status='missing_cache',error=str(e))
    except (ValueError,KeyError,TypeError,ArithmeticError) as e:result.update(status='failed',error=str(e))
    results.append(result);journal.write(json.dumps(result,default=str)+'\n');journal.flush()
    if index<=4 or index%25==0 or result['status'] in {'failed','missing_cache','held_identity','no_usable_records'}:
     print(f"[{args.command.upper()}] {index}/{len(queue)} {issuer['symbol']}: {result['status']}; ready={result.get('records_ready',0)} inserted={result.get('inserted',0)} updated={result.get('updated',0)}",flush=True)
  if any(r['status'] in {'failed','missing_cache','no_usable_records'} for r in results):code=2
 except (Exception,KeyboardInterrupt) as e:
  stop_reason=type(e).__name__+': '+str(e);print('[STOPPED]',stop_reason);code=1
 finally:
  if conn is not None:
   try:
    conn.rollback()
    if locked:
     cur=conn.cursor();cur.execute("SELECT RELEASE_LOCK('dsci551_financial_loader')");cur.fetchall();cur.close()
   finally:conn.close()
  totals={k:sum(r.get(k,0) for r in results) for k in ['records_ready','inserted','updated','unchanged','newer_existing_preserved','empty_endpoints','quarantined_records']}
  summary={'phase':args.command,'version':VERSION,'period_end_from':str(start),'period_end_to':str(end),
   'selected_issuers':len(queue),'processed_issuers':len(results),'status_counts':dict(Counter(r['status'] for r in results)),
   'totals':totals,'quality_actions':dict(counts),'quality_events_file':str(quality),'exit_code':code,'stop_reason':stop_reason,
   'note':'Vendor standardized statements, reported currencies retained. Not point-in-time; quarter cash-flow duration basis and per-share class basis not independently verified.'}
  p=args.report_dir/('financial_'+args.command+'_'+tag+'.json');save_json(p,summary);save_csv(p.with_suffix('.csv'),results)
  save_csv(args.report_dir/('financial_coverage_'+tag+'.csv'),details);print('Summary:',p)
 return code


def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('command',choices=['download','check','load'])
 group=parser.add_mutually_exclusive_group(required=True);group.add_argument('--all',action='store_true');group.add_argument('--symbols')
 parser.add_argument('--universe',type=Path,default=BASE/'universe_final_v1_1.csv')
 parser.add_argument('--from-date',default='2021-11-14');parser.add_argument('--to-date',default='2026-11-13')
 parser.add_argument('--hold-symbols',default='',help='Additional issuer holds. USDE is always held in this version.')
 parser.add_argument('--cache-dir',type=Path,default=BASE/'data'/'financials_v1'/'cache')
 parser.add_argument('--report-dir',type=Path,default=BASE/'data'/'financials_v1'/'reports')
 parser.add_argument('--rpm',type=float,default=100);parser.add_argument('--workers',type=int,default=4)
 parser.add_argument('--refresh',action='store_true');parser.add_argument('--max-new-tasks',type=int)
 args=parser.parse_args()
 try:
  start,end=date.fromisoformat(args.from_date),date.fromisoformat(args.to_date)
  if start>end or end>date.today():raise ValueError('Invalid report-period-end window')
  if not 0<args.rpm<=300 or not 1<=args.workers<=8:raise ValueError('Invalid rpm/workers setting')
  if args.max_new_tasks is not None and args.max_new_tasks<1:raise ValueError('Invalid new-task cap')
  if args.command!='download' and (args.refresh or args.max_new_tasks):raise ValueError('refresh/task cap apply only to download')
  queue=issuer_queue(args);tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
  args.report_dir.mkdir(parents=True,exist_ok=True)
  save_csv(args.report_dir/('issuer_queue_'+tag+'.csv'),queue)
  print('Selected issuer groups:',len(queue),'; source symbols:',','.join(i['symbol'] for i in queue[:6]),flush=True)
  if args.command=='download':return download(args,queue,start,end,tag)
  return check_or_load(args,queue,start,end,tag)
 except (Exception,KeyboardInterrupt) as e:
  print('[STOPPED]',type(e).__name__,str(e));return 1

if __name__=='__main__':sys.exit(main())
