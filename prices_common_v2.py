"""Shared price acquisition, validation and MySQL transformation logic."""
import csv
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timezone
import calendar
from decimal import Decimal, ROUND_HALF_EVEN, localcontext, InvalidOperation
from pathlib import Path

BASE = Path(__file__).resolve().parent
START = '2021-11-14'
END = '2026-11-13'
ENDPOINTS = {
    'raw': 'historical-price-eod/non-split-adjusted',
    'adj': 'historical-price-eod/dividend-adjusted',
}
PRICE_FIELDS = ['open','high','low','close']
SIDE_FIELDS = {side: [side+'_'+k for k in PRICE_FIELDS] +
    ['volume' if side=='raw' else 'adj_volume', side+'_fetched_at']
    for side in ENDPOINTS}
VALUE_FIELDS = SIDE_FIELDS['raw']+SIDE_FIELDS['adj']+['source']
# The CLGN -> OPHI identity mapping does not by itself verify FMP historical continuity.
HISTORY_START = {'OPHI': date(2026,11,13)}


def utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'),parse_float=Decimal)


def write_json(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    os.replace(temp,path)


def write_csv(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    fields = list(dict.fromkeys(k for r in rows for k in r)) or ['status']
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)


def add_arguments(parser):
    selection=parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--symbols',help='Comma-separated approved FMP symbols')
    selection.add_argument('--all',action='store_true',help='Select the full corrected universe')
    parser.add_argument('--from-date',default=START)
    parser.add_argument('--to-date',default=END)
    parser.add_argument('--universe',type=Path,default=BASE/'universe_final_v1_1.csv')
    parser.add_argument('--manifest',type=Path,default=BASE/'loader_manifest.json')
    parser.add_argument('--cache-dir',type=Path,default=BASE/'data'/'prices_v1'/'cache')
    parser.add_argument('--report-dir',type=Path,default=BASE/'data'/'prices_v1'/'reports')


def inputs(args):
    start,end=date.fromisoformat(args.from_date),date.fromisoformat(args.to_date)
    if start>end or end>=date.today():
        raise ValueError('Require from <= to < today; use completed historical days')
    # One request per symbol/endpoint: do not silently exceed a five-year window.
    anniversary = date(start.year+5,start.month,min(start.day,calendar.monthrange(start.year+5,start.month)[1]))
    if end>anniversary:
        raise ValueError('Use a window no longer than five years')
    raw=args.universe.read_bytes()
    manifest=read_json(args.manifest)
    if hashlib.sha256(raw).hexdigest()!=manifest['universe_sha256']:
        raise ValueError('Universe checksum mismatch')
    with args.universe.open(encoding='utf-8-sig',newline='') as f:
        rows=list(csv.DictReader(f))
    if len(rows)!=manifest['securities']:
        raise ValueError('Unexpected universe count')
    if len({r['symbol'] for r in rows})!=len(rows):
        raise ValueError('Ambiguous FMP symbols; review before requesting prices')
    if not args.all:
        selected=[s.strip() for s in args.symbols.split(',') if s.strip()]
        if not selected or len(set(selected))!=len(selected):
            raise ValueError('Symbols must be nonempty and unique')
        lookup={r['symbol']:r for r in rows}
        missing=set(selected)-lookup.keys()
        if missing:raise ValueError('Symbols outside approved universe: '+','.join(sorted(missing)))
        rows=[lookup[s] for s in selected]
    return rows,start,end,manifest['universe_sha256']


def cache_path(root,symbol,side,start,end):
    token='|'.join([symbol,ENDPOINTS[side],str(start),str(end)])
    return root/(hashlib.sha256(token.encode()).hexdigest()+'.json')


def metadata(symbol,side,start,end):
    return {'endpoint':ENDPOINTS[side],
            'parameters':{'symbol':symbol,'from':str(start),'to':str(end)}}


def fetch_time(value):
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:raise ValueError('Missing timezone in fetch timestamp')
    return result.astimezone(timezone.utc).replace(tzinfo=None)


def decimal_price(value):
    if value is None or isinstance(value,bool):raise ValueError('Missing/non-numeric price')
    number=Decimal(str(value))
    if not number.is_finite() or number<=0 or number>=Decimal('1e26'):
        raise ValueError('Price outside DECIMAL(38,12) positive range')
    with localcontext() as ctx:
        ctx.prec=60
        rounded=number.quantize(Decimal('0.000000000001'),rounding=ROUND_HALF_EVEN)
    if rounded<=0 or rounded>=Decimal('1e26'):raise ValueError('Price cannot fit database precision')
    return rounded,rounded!=number


def parse_volume(value):
    """Preserve finite nonnegative provider volume exactly as DECIMAL(38,12)."""
    if value is None:return None
    if isinstance(value,bool):raise ValueError('Boolean volume')
    try:n=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):raise ValueError('Nonnumeric volume') from None
    if not n.is_finite() or n<0 or n>=Decimal('1e26'):
        raise ValueError('Volume outside nonnegative DECIMAL(38,12) range')
    with localcontext() as ctx:
        ctx.prec=60
        quantized=n.quantize(Decimal('0.000000000001'))
    if quantized!=n:raise ValueError('Volume needs more than 12 decimal places; not rounded')
    return quantized


def validate_payload(payload,symbol,side,start,end):
    expected=metadata(symbol,side,start,end)
    if not isinstance(payload,dict) or any(payload.get(k)!=v for k,v in expected.items()):
        raise ValueError('Cache request identity mismatch')
    fetched=fetch_time(payload['fetched_at_utc']);records=payload['data']
    if not isinstance(records,list):raise ValueError('Response is not an array')
    if len(records)>=5000:raise ValueError('Possible response truncation')
    output={};seen=set();events=[];rounded_count=missing_volume=decimal_volumes=bad_volumes=bad_prices=0
    for record in records:
        if not isinstance(record,dict) or record.get('symbol')!=symbol:
            raise ValueError('Source symbol mismatch: quarantine entire security for identity review')
        day=date.fromisoformat(record['date'])
        if not start<=day<=end:raise ValueError('Date outside requested window')
        if day in seen:raise ValueError('Duplicate source date: review entire security')
        seen.add(day)
        if day.weekday()>=5:
            raise ValueError('Weekend date in equity history: quarantine entire security for identity review')
        def event(issue,action,value=''):
            return {'symbol':symbol,'side':side,'trade_date':str(day),'issue':issue,
                    'action':action,'source_value':str(value),
                    'record_json':json.dumps(record,ensure_ascii=False,default=str)}
        values={};errors=[];local_round=0
        for field in PRICE_FIELDS:
            source_field='adj'+field.title()
            try:
                values[field],rounded=decimal_price(record.get(source_field));local_round+=rounded
            except (ValueError,TypeError,ArithmeticError):errors.append('invalid_'+source_field)
        if not errors and not values['low']<=min(values['open'],values['close'])<=max(values['open'],values['close'])<=values['high']:
            errors.append('invalid_OHLC_ordering')
        if errors:
            events.append(event(';'.join(errors),'quarantine_this_endpoint_date'))
            bad_prices+=1;continue
        rounded_count+=local_round
        original=record.get('volume')
        try:
            vol=parse_volume(original)
            if vol is not None and vol!=vol.to_integral_value():
                decimal_volumes+=1
                events.append(event('fractional_provider_volume','preserved_exact_decimal',original))
        except ValueError as error:
            vol=None;bad_volumes+=1
            events.append(event(str(error),'NULL_volume_only;source_preserved',original))
        missing_volume+=vol is None
        out={side+'_'+k:v for k,v in values.items()}
        out['volume' if side=='raw' else 'adj_volume']=vol
        out[side+'_fetched_at']=fetched;output[day]=out
    return output,{'source_rows':len(records),'quarantined_price_sides':bad_prices,
        'rounded_values':rounded_count,'missing_volumes':missing_volume,
        'decimal_volume_count':decimal_volumes,'invalid_volume_count':bad_volumes,'qa_events':events}


DIAGNOSTIC_MANIFEST_SHA256='9848ad769f5c5ead95b9f2908c74bf1f63421b003585df01320ac6f1277c0a48'


def load_diagnostic_manifest():
    path=BASE/'price_diagnostic_manifest_v2.csv'
    if hashlib.sha256(path.read_bytes()).hexdigest()!=DIAGNOSTIC_MANIFEST_SHA256:
        raise ValueError('Diagnostic manifest checksum mismatch')
    with path.open(encoding='utf-8',newline='') as f:
        return {(r['symbol'],r['side']):r for r in csv.DictReader(f)}


def read_pair(root,symbol,start,end,diagnostics_dir=None):
    if symbol=='USDE':raise ValueError('USDE_PRICE_IDENTITY_HOLD: suspected cross-asset symbol collision; no price imports')
    diagnostics_dir=diagnostics_dir or BASE/'data'/'prices_v1'/'diagnostics'
    sides={};stats={};provenance={};all_events=[]
    for side in ENDPOINTS:
        path=cache_path(root,symbol,side,start,end);source='normal_cache'
        if not path.exists():
            entry=load_diagnostic_manifest().get((symbol,side))
            if not entry:raise FileNotFoundError('No normal cache or pinned diagnostic response for '+symbol+' '+side)
            path=diagnostics_dir/'responses'/entry['response_filename'];source='diagnostic_response'
            if not path.exists():raise FileNotFoundError('Missing diagnostic response: '+str(path))
            if hashlib.sha256(path.read_bytes()).hexdigest()!=entry['response_sha256']:
                raise ValueError('Diagnostic response checksum mismatch: '+symbol+' '+side)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        sides[side],stats[side]=validate_payload(read_json(path),symbol,side,start,end)
        provenance[side]={'file':str(path),'sha256':digest,'kind':source}
        for event in stats[side]['qa_events']:
            event.update(response_file=str(path),response_sha256=digest);all_events.append(event)
    dates=sorted(sides['raw'].keys()|sides['adj'].keys());held={d for d in dates if d<HISTORY_START.get(symbol,date.min)}
    rows=[]
    for day in dates:
        if day in held:
            all_events.append({'symbol':symbol,'side':'both','trade_date':str(day),
                'issue':'historical_ticker_continuity_unverified','action':'hold_date','source_value':'',
                'record_json':'','response_file':'','response_sha256':''});continue
        row={k:None for k in VALUE_FIELDS};row.update(trade_date=day,source='fmp')
        row.update(sides['raw'].get(day,{}));row.update(sides['adj'].get(day,{}));rows.append(row)
    coverage={'raw_rows':stats['raw']['source_rows'],'adjusted_rows':stats['adj']['source_rows'],
        'raw_only_dates':len(sides['raw'].keys()-sides['adj'].keys()),
        'adjusted_only_dates':len(sides['adj'].keys()-sides['raw'].keys()),
        'history_rows_held':len(held),'rows_ready':len(rows),
        'first_date':str(rows[0]['trade_date']) if rows else '',
        'last_date':str(rows[-1]['trade_date']) if rows else '',
        'qa_events':all_events}
    for field in ['rounded_values','missing_volumes','decimal_volume_count','invalid_volume_count','quarantined_price_sides']:
        coverage[field]=sum(x[field] for x in stats.values())
    for side in ENDPOINTS:
        for field,value in provenance[side].items():coverage[side+'_response_'+field]=value
    return rows,coverage


@contextmanager
def exclusive_file(path):
    """Advisory lock releases on process exit, including after a crash."""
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
