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
    if value is None:return None
    if isinstance(value,bool):raise ValueError('Boolean volume')
    try:
        n=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError('Volume is not numeric') from None
    if not n.is_finite() or n<0 or n!=n.to_integral_value() or n>18446744073709551615:
        raise ValueError('Volume is not a BIGINT UNSIGNED integer')
    return int(n)


def validate_payload(payload,symbol,side,start,end):
    expected=metadata(symbol,side,start,end)
    if not isinstance(payload,dict) or any(payload.get(k)!=v for k,v in expected.items()):
        raise ValueError('Cache request identity mismatch')
    fetched=fetch_time(payload['fetched_at_utc'])
    records=payload['data']
    if not isinstance(records,list):raise ValueError('Expected an array, not an API error/object')
    if len(records)>=5000:raise ValueError('Possible response truncation; split the date window')
    output={};rounded_count=0;missing_volume=0;volume_anomalies=[]
    for r in records:
        if not isinstance(r,dict) or r.get('symbol')!=symbol:
            raise ValueError('Response symbol mismatch')
        day=date.fromisoformat(r['date'])
        if not start<=day<=end:raise ValueError('Response date outside request window')
        if day in output:raise ValueError('Duplicate source trading date')
        values={}
        # Both of these stable endpoints use adjOpen/adjHigh/adjLow/adjClose.
        # The ENDPOINT, not the field name, determines raw vs adjusted meaning.
        for field in PRICE_FIELDS:
            values[field],rounded=decimal_price(r['adj'+field.title()])
            rounded_count+=rounded
        if not values['low']<=min(values['open'],values['close'])<=max(values['open'],values['close'])<=values['high']:
            raise ValueError('Invalid OHLC ordering')
        original_volume=r.get('volume')
        try:
            vol=parse_volume(original_volume)
        except ValueError as error:
            vol=None
            volume_anomalies.append({'symbol':symbol,'side':side,'trade_date':str(day),
                'source_volume':str(original_volume),'reason':str(error),
                'destination_field':'volume' if side=='raw' else 'adj_volume',
                'action':'NULL_in_transformed_input;original_preserved_in_cache'})
        missing_volume+=vol is None
        out={side+'_'+k:v for k,v in values.items()}
        out['volume' if side=='raw' else 'adj_volume']=vol
        out[side+'_fetched_at']=fetched
        output[day]=out
    return output,{'rounded_values':rounded_count,'missing_volumes':missing_volume,
                   'volume_anomalies':volume_anomalies}


def read_pair(root,symbol,start,end):
    sides={};stats={};hashes={}
    for side in ENDPOINTS:
        path=cache_path(root,symbol,side,start,end)
        sides[side],stats[side]=validate_payload(read_json(path),symbol,side,start,end)
        hashes[side]=hashlib.sha256(path.read_bytes()).hexdigest()
    dates=sorted(sides['raw'].keys()|sides['adj'].keys())
    held=[d for d in dates if d<HISTORY_START.get(symbol,date.min)]
    rows=[]
    for day in dates:
        if day in held:continue
        row={k:None for k in VALUE_FIELDS}
        row.update(trade_date=day,source='fmp')
        row.update(sides['raw'].get(day,{}));row.update(sides['adj'].get(day,{}))
        rows.append(row)
    return rows,{
        'raw_rows':len(sides['raw']),'adjusted_rows':len(sides['adj']),
        'raw_only_dates':len(sides['raw'].keys()-sides['adj'].keys()),
        'adjusted_only_dates':len(sides['adj'].keys()-sides['raw'].keys()),
        'history_rows_held':len(held),'rows_ready':len(rows),
        'first_date':str(rows[0]['trade_date']) if rows else '',
        'last_date':str(rows[-1]['trade_date']) if rows else '',
        'rounded_values':sum(x['rounded_values'] for x in stats.values()),
        'missing_volumes':sum(x['missing_volumes'] for x in stats.values()),
        'volume_anomaly_count':sum(len(x['volume_anomalies']) for x in stats.values()),
        'volume_anomaly_details':[a for x in stats.values() for a in x['volume_anomalies']],
        'raw_cache_sha256':hashes['raw'],'adj_cache_sha256':hashes['adj'],
    }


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
