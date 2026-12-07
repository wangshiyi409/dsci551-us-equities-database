"""Download raw + adjusted price JSON. Does not connect to MySQL."""
import argparse
import getpass
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request,urlopen
from prices_common import (add_arguments,inputs,ENDPOINTS,metadata,cache_path,
    read_json,validate_payload,write_json,write_csv,stamp,exclusive_file)


class StopDownload(Exception):pass


class Client:
    def __init__(self,rpm):self.interval=60/rpm;self.last=0;self.key=None;self.requests=0
    def fetch(self,symbol,side,start,end):
        if self.key is None:self.key=getpass.getpass('FMP API key (hidden): ').strip()
        if not self.key:raise StopDownload('Missing API key')
        meta=metadata(symbol,side,start,end)
        url='https://financialmodelingprep.com/stable/'+ENDPOINTS[side]+'?'+urlencode({**meta['parameters'],'apikey':self.key})
        for attempt in range(4):
            delay=self.interval-(time.monotonic()-self.last)
            if delay>0:time.sleep(delay)
            self.last=time.monotonic();self.requests+=1
            try:
                with urlopen(Request(url,headers={'User-Agent':'DSCI551-Prices/1'}),timeout=60) as response:
                    raw=response.read().decode('utf-8-sig')
                data=json.loads(raw,parse_float=Decimal)
                if not isinstance(data,list):
                    raise StopDownload('FMP returned an error/object instead of an array. Check endpoint access and API plan; response body is not logged.')
                meta['fetched_at_utc']=stamp()
                _,stats=validate_payload({**meta,'data':data},symbol,side,start,end)
                if stats['volume_anomalies']:
                    first=stats['volume_anomalies'][0]
                    print(f"[VOLUME REVIEW] {symbol} {side}: {len(stats['volume_anomalies'])} anomalies; first={first['trade_date']} value={first['source_volume']}. Original response preserved; loader uses NULL for affected volumes.",flush=True)
                # Preserve source number literals; never include the API key in files.
                text=json.dumps(meta,ensure_ascii=False)[:-1]+', "data":'+raw+'}'
                return text,len(data)
            except HTTPError as e:
                status=e.code
                retry=e.headers.get('Retry-After','')
                e.close()
                if status in {401,402,403}:
                    raise StopDownload(f'FMP HTTP {status}: check API key/endpoint permissions. No further requests attempted.') from None
                if status not in {429,500,502,503,504}:raise ValueError(f'HTTP {status}') from None
                if attempt==3:
                    if status==429:raise StopDownload('Repeated rate limiting (429); resume later with a lower --rpm') from None
                    raise ValueError(f'HTTP {status} after retries') from None
                wait=max(2**(attempt+1),int(retry) if retry.isdigit() else 0)
                if wait>60:raise StopDownload('Server requested a long Retry-After; stop and resume later') from None
                time.sleep(wait)
            except (URLError,TimeoutError,OSError):
                if attempt==3:raise ValueError('Network request failed after retries') from None
                time.sleep(2**(attempt+1))


def main():
    p=argparse.ArgumentParser(description=__doc__);add_arguments(p)
    p.add_argument('--rpm',type=float,default=100,help='Request cap per minute; lower to fit your plan')
    p.add_argument('--refresh',action='store_true',help='Intentionally replace all selected caches')
    p.add_argument('--max-new-requests',type=int,help='Optional cap on new endpoint tasks this run (retries extra)')
    args=p.parse_args();results=[];code=0;reason='';client=None
    try:
        rows,start,end,universe_hash=inputs(args)
        if not 0<args.rpm<=600:raise ValueError('--rpm must be >0 and <=600')
        if args.max_new_requests is not None and args.max_new_requests<1:raise ValueError('Invalid task cap')
        args.report_dir.mkdir(parents=True,exist_ok=True)
        tag=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        journal=args.report_dir/('download_'+tag+'.jsonl')
        client=Client(args.rpm);new_tasks=0
        print(f'Selected {len(rows)} securities; {2*len(rows)} endpoint tasks; dates={start}..{end}; cap={args.rpm}/min',flush=True)
        with exclusive_file(args.cache_dir/'download.lock'),journal.open('a',encoding='utf-8') as log:
            for row in rows:
                for side in ENDPOINTS:
                    symbol=row['symbol'];path=cache_path(args.cache_dir,symbol,side,start,end)
                    result={'symbol':symbol,'side':side,'endpoint':ENDPOINTS[side],
                            'from':str(start),'to':str(end),'cache_file':str(path)}
                    valid=False
                    if path.exists() and not args.refresh:
                        try:
                            parsed,_=validate_payload(read_json(path),symbol,side,start,end)
                            result.update(status='cached',rows=len(parsed));valid=True
                        except (ValueError,KeyError,TypeError):pass
                    if not valid:
                        if args.max_new_requests is not None and new_tasks>=args.max_new_requests:
                            raise StopDownload('Requested new-task cap reached. Resume with the same command.')
                        new_tasks+=1
                        try:
                            text,count=client.fetch(symbol,side,start,end)
                            path.parent.mkdir(parents=True,exist_ok=True)
                            temp=path.with_suffix('.json.tmp');temp.write_text(text,encoding='utf-8');os.replace(temp,path)
                            result.update(status='downloaded',rows=count)
                        except StopDownload as e:
                            result.update(status='stopped',error=str(e));results.append(result)
                            log.write(json.dumps(result)+'\n');log.flush();raise
                        except (ValueError,KeyError,TypeError) as e:
                            result.update(status='failed',error=type(e).__name__+': '+str(e))
                    results.append(result);log.write(json.dumps(result)+'\n');log.flush()
                    if len(results)<=8 or len(results)%50==0 or result['status']=='failed':
                        print(f"[DOWNLOAD] {len(results)}/{2*len(rows)} {symbol} {side}: {result['status']}; rows={result.get('rows',0)}",flush=True)
        if any(r['status']=='failed' for r in results):code=2
    except (Exception,KeyboardInterrupt) as e:
        reason=str(e) if not isinstance(e,KeyboardInterrupt) else 'Interrupted; completed caches remain reusable'
        print('[STOPPED]',reason);code=1
    finally:
        if 'tag' in locals():
            summary={'mode':'download','from':str(start),'to':str(end),'selected_securities':len(rows),
                'planned_endpoint_tasks':2*len(rows),'counts':dict(Counter(r['status'] for r in results)),
                'http_requests_this_run':client.requests if client else 0,
                'reason':reason,'universe_sha256':universe_hash,
                'note':'Task success can contain an empty array; loading/coverage checks are separate.'}
            path=args.report_dir/('download_'+tag+'.json');write_json(path,summary)
            write_csv(path.with_suffix('.csv'),results)
            print('Summary:',path)
        print('No MySQL connection was made. Rerun the same command to reuse valid caches.')
    return code

if __name__=='__main__':sys.exit(main())
