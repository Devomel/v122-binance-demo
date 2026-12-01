"""V12.2 London forward-test. Binance DEMO ONLY. Python 3.10+.
Read-only by default. --trade explicitly enables demo orders.
"""
import argparse, csv, getpass, hashlib, hmac, http.client, json, os, re, sys, time, urllib.parse
from pathlib import Path
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from datetime import datetime, timezone
import signal as sig_mod
import pandas as pd
import exchange_calendars as xc

BASE = 'https://demo-fapi.binance.com'
# symbol -> leverage. Margin per position is MARGIN, so notional = MARGIN*leverage (3000 crypto, 1500 stocks/pre-IPO, 750 TSLA: Demo caps TSLA at 5x).
# MSFTUSDT, CRWVUSDT and AMDUSDT are not listed on Binance Demo, so they are not traded.
SYMBOLS = {'ETHUSDT':20, 'NVDAUSDT':10, 'SOLUSDT':20, 'BNBUSDT':20, 'XRPUSDT':20, 'TSLAUSDT':5, 'AMZNUSDT':10,
           # stocks / pre-IPO (TradFi perpetuals; Demo max 10x for MSTR/COIN/PLTR/CRCL)
           'MSTRUSDT':10, 'COINUSDT':10, 'PLTRUSDT':10, 'CRCLUSDT':10, 'SPCXUSDT':10, 'OPENAIUSDT':10,
           # crypto
           'BTCUSDT':20, 'BCHUSDT':20, 'ZECUSDT':20, 'HYPEUSDT':20, 'NEARUSDT':20, 'SUIUSDT':20, 'ENAUSDT':20,
           'TAOUSDT':20, 'AVAXUSDT':20, 'AAVEUSDT':20, 'UNIUSDT':20, 'LINKUSDT':20}
ROOT = Path(__file__).resolve().parent
STATE = ROOT/'state.json'
MARGIN = 150
BUDGET = 4000  # room for one MARGIN position on every symbol at once (25*150 + reserve)
WAIT = 900_000
HOLD = 7_200_000
BAR = 1_800_000
CAL = xc.get_calendar('XLON')
D = lambda x: Decimal(str(x))

def snap(x, step, up=False):
    step=D(step); return ((D(x)/step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*step).quantize(step)

def fmt(x): return format(D(x), 'f')
def nowms(): return int(time.time()*1000)
def stamp(ms): return pd.Timestamp(ms, unit='ms', tz='UTC')
def session(ms):
    t=stamp(ms); day=t.normalize().tz_localize(None)
    try:
        if not CAL.is_session(day): return None
        op=CAL.session_open(day); cl=CAL.session_close(day)
        return int(cl.timestamp()*1000) if op<=t<cl else None
    except Exception: return None

def log(event, symbol='', detail=''):
    t=datetime.now(timezone.utc).isoformat(timespec='seconds')
    print(t,event,symbol,detail,flush=True)
    p=ROOT/'events.csv'; new=not p.exists()
    with p.open('a',newline='',encoding='utf-8') as f:
        w=csv.writer(f)
        if new:w.writerow(['utc','event','symbol','detail'])
        w.writerow([t,event,symbol,detail])

class APIError(Exception):
    def __init__(self,code,detail=''):
        self.code=code; super().__init__(f'{code}: {detail}')
class API:
    """Signed REST client with one persistent HTTPS connection (keep-alive: ~0.3 s instead of ~0.9 s per call).
    Not thread-safe: use one instance per thread. Redirects are never followed."""
    IDLE = 15  # reconnect if the connection was idle longer than this (server may have closed it)
    def __init__(self,key,secret):
        self.key=key; self.secret=secret; self.offset=0; self.host=urllib.parse.urlsplit(BASE).hostname; self.conn=None; self.used=0
    def close(self):
        if self.conn:
            try:self.conn.close()
            except Exception:pass
        self.conn=None
    def call(self,path,p=None,method='GET',signed=True):
        p=dict(p or {}); headers={'Accept':'application/json'}
        if signed:
            p.update(timestamp=nowms()+self.offset,recvWindow=10000)
        q=urllib.parse.urlencode(p)
        if signed:
            q+='&signature='+hmac.new(self.secret.encode(),q.encode(),hashlib.sha256).hexdigest(); headers['X-MBX-APIKEY']=self.key
        url=path+('?'+q if q else '')
        # Only reads are retried after a dropped keep-alive connection; orders/cancels are never re-sent blindly.
        for attempt in (0,1) if method=='GET' else (0,):
            if self.conn is None or time.monotonic()-self.used>self.IDLE:
                self.close(); self.conn=http.client.HTTPSConnection(self.host,timeout=8)
            try:
                self.conn.request(method,url,headers=headers); r=self.conn.getresponse(); body=r.read(); self.used=time.monotonic()
                break
            except (OSError,TimeoutError,http.client.HTTPException):
                self.close()
                if attempt==0 and method=='GET':continue
                raise APIError('NETWORK','unknown execution status') from None
        if r.status>=400:
            try: code=json.loads(body).get('code',r.status)
            except Exception: code=r.status
            # Do not log server messages, URLs or credentials.
            raise APIError(code,f'HTTP {r.status}')
        if 300<=r.status<400:raise APIError(r.status,'redirect refused')
        try:return json.loads(body)
        except ValueError:raise APIError('NETWORK','invalid response') from None
    def sync(self): self.offset=int(self.call('/fapi/v1/time',signed=False)['serverTime'])-nowms()
    def get(self,path,**p):return self.call(path,p)
    def post(self,path,**p):return self.call(path,p,'POST')
    def delete(self,path,**p):return self.call(path,p,'DELETE')
    def public(self,path,**p):return self.call(path,p,signed=False)
    def clock(self):return nowms()+self.offset

def candles(api,symbol,interval,limit,until):
    rows=api.public('/fapi/v1/klines',symbol=symbol,interval=interval,limit=limit,endTime=until-1)
    rows=[r for r in rows if int(r[6])<until]
    b=pd.DataFrame([r[:5] for r in rows],columns=['time','open','high','low','close'])
    if b.empty:raise ValueError('no closed candles')
    b.index=pd.to_datetime(b.pop('time'),unit='ms',utc=True)
    return b.astype(float).sort_index().loc[lambda x:~x.index.duplicated()]

def rma(s,n=14):
    a=s.dropna(); out=pd.Series(float('nan'),index=s.index)
    if len(a)<n:return out
    tail=pd.concat([pd.Series([a.iloc[:n].mean()],index=a.index[n-1:n]),a.iloc[n:]])
    out.loc[tail.index]=tail.ewm(alpha=1/n,adjust=False).mean(); return out

def trend(b):
    c=b.close; return c.ewm(span=20,adjust=False).mean()-c.ewm(span=50,adjust=False).mean()

def evaluate(b,b6,signal_ms,tick):
    # Only higher-TF bars closed at START of the 30m signal candle.
    t=stamp(signal_ms); start=t-pd.Timedelta(minutes=30)
    if len(b)<300 or len(b6)<150 or b.index[-1]!=start:raise ValueError('insufficient/stale 30m or 6h history')
    if (b.index[-1]-b.index[-9])!=pd.Timedelta(hours=4):raise ValueError('gap in recent 30m candles')
    b90=b.resample('90min').agg(dict(open='first',high='max',low='min',close='last')).dropna()
    b90=b90[b90.index+pd.Timedelta(minutes=90)<=start]
    b6=b6[b6.index+pd.Timedelta(hours=6)<=start]
    if len(b90)<90 or len(b6)<100:raise ValueError('insufficient higher TF history')
    if start-(b90.index[-1]+pd.Timedelta(minutes=90))>=pd.Timedelta(minutes=90) or start-(b6.index[-1]+pd.Timedelta(hours=6))>=pd.Timedelta(hours=6):raise ValueError('stale higher TF')
    c=b.close; ema=c.ewm(span=20,adjust=False).mean(); delta=c.diff()
    rsi=100-100/(1+rma(delta.clip(lower=0))/rma(-delta.clip(upper=0)))
    atr=rma(pd.concat([b.high-b.low,(b.high-c.shift()).abs(),(b.low-c.shift()).abs()],axis=1).max(axis=1))
    px=float(c.iloc[-1]); a=float(atr.iloc[-1]); r=float(rsi.iloc[-1]); v90=float(trend(b90).iloc[-1]); v6=float(trend(b6).iloc[-1])
    side=0
    if .0015<=a/px<=.02:
        if v90>0 and v6>0 and b.low.iloc[-2]<=ema.iloc[-2]*1.003 and px>ema.iloc[-1] and px>b.open.iloc[-1] and 31<=r<=52:side=1
        if v90<0 and v6<0 and b.high.iloc[-2]>=ema.iloc[-2]*.997 and px<ema.iloc[-1] and px<b.open.iloc[-1] and 48<=r<=69:side=-1
    dist=max(px-b.low.iloc[-8:].min()+a*.15,a*1.2) if side==1 else max(b.high.iloc[-8:].max()+a*.15-px,a*1.2)
    detail=f'close={px:.5f} RSI={r:.2f} ATR%={a/px*100:.3f} trend90={v90:.5f} trend6h={v6:.5f}'
    if not side or not .002<=dist/px<=.03:return None,detail
    dist=snap(dist,tick,True); cost=D(px)*D('.002')
    target=snap(max(dist*D('2.1'),2*(dist+cost)+cost),tick,True)
    entry=snap(D(px)*(1-side*D('.0015')),tick,side<0)
    return {'side':side,'signal':signal_ms,'entry':fmt(entry),'dist':fmt(dist),'target':fmt(target),'signal_price':px},detail

def signal(api,s,t,tick):
    return evaluate(candles(api,s,'30m',1200,t),candles(api,s,'6h',400,t),t,tick)

def save(data):
    tmp=STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(data,indent=2),encoding='utf-8'); os.replace(tmp,STATE)

def position(api,s):
    rows=api.get('/fapi/v3/positionRisk',symbol=s)
    live=[x for x in rows if D(x['positionAmt'])!=0]
    if any(x.get('positionSide')!='BOTH' for x in live) or len(live)>1:raise ValueError('hedge mode not supported')
    return live[0] if live else None

def orders(api,s):return api.get('/fapi/v1/openOrders',symbol=s)
def algos(api,s):return api.get('/fapi/v1/openAlgoOrders',symbol=s)
def query(api,s,cid):
    try:return api.get('/fapi/v1/order',symbol=s,origClientOrderId=cid)
    except APIError as e:
        if e.code==-2013:return None
        raise

def wallet(api):
    a=next(x for x in api.get('/fapi/v3/balance') if x['asset']=='USDT');return float(a['balance']),float(a['availableBalance'])

def filters(api):
    rows={x['symbol']:x for x in api.public('/fapi/v1/exchangeInfo')['symbols']}; result={}
    for s,lev in SYMBOLS.items():
        row=rows[s]; assert row['status']=='TRADING' and row['marginAsset']=='USDT'
        f={x['filterType']:x for x in row['filters']}; result[s]={'tick':f['PRICE_FILTER']['tickSize'],'step':f['LOT_SIZE']['stepSize'],'minqty':f['LOT_SIZE']['minQty'],'minnotional':f['MIN_NOTIONAL']['notional']}
        b=api.get('/fapi/v1/leverageBracket',symbol=s); b=b[0] if isinstance(b,list) else b
        allowed=next(int(x['initialLeverage']) for x in b['brackets'] if float(x['notionalFloor'])<=MARGIN*lev<float(x['notionalCap']))
        if lev>allowed:raise ValueError(f'{s} leverage {lev} unavailable')
        fee=api.get('/fapi/v1/commissionRate',symbol=s)
        log('CONTRACT',s,f'leverage={lev} filters={result[s]} maker={fee["makerCommissionRate"]} taker={fee["takerCommissionRate"]}')
    return result

def configure(api,s):
    try:api.post('/fapi/v1/marginType',symbol=s,marginType='ISOLATED')
    except APIError as e:
        if e.code!=-4046:raise
    result=api.post('/fapi/v1/leverage',symbol=s,leverage=SYMBOLS[s]); assert int(result['leverage'])==SYMBOLS[s]

def cancel_entry(api,s,st):
    try:api.delete('/fapi/v1/order',symbol=s,origClientOrderId=st['cid'])
    except APIError as e:
        if e.code not in (-2011,-2013):raise
    o=query(api,s,st['cid'])
    if o and o['status'] in ('NEW','PARTIALLY_FILLED'):raise APIError('CANCEL','entry still active')
    return o

def close_position(api,s,p,st):
    # Reduce-only prevents an exit from reversing the position on a race.
    cid=st['cid']+'-X'; existing=query(api,s,cid)
    if existing:
        if existing['status'] in ('NEW','PARTIALLY_FILLED'):return
        if D(p['positionAmt'])!=0:raise APIError('EXIT','residual position: inspect manually')
        return
    api.post('/fapi/v1/order',symbol=s,side='SELL' if D(p['positionAmt'])>0 else 'BUY',type='MARKET',quantity=fmt(abs(D(p['positionAmt']))),reduceOnly='true',newClientOrderId=cid,newOrderRespType='RESULT')
    log('EXIT_SENT',s,cid)

def owned_cleanup(api,s,st):
    for a in algos(api,s):
        if a.get('clientAlgoId') in (st['cid']+'-SL',st['cid']+'-TP'):
            try:api.delete('/fapi/v1/algoOrder',clientAlgoId=a['clientAlgoId'])
            except APIError as e:
                if e.code not in (-2011,-2013):raise
    if any(a.get('clientAlgoId') in (st['cid']+'-SL',st['cid']+'-TP') for a in algos(api,s)):raise APIError('CLEANUP','conditional orders remain')

def protect(api,s,p,st,f):
    side=st['side']; entry=D(p['entryPrice']); tick=f['tick']; dist=D(st['dist']); target=D(st['target'])
    if (D(p['positionAmt'])>0)!=(side>0):raise ValueError('position direction mismatch')
    sl=snap(entry-side*dist,tick,side>0); tp=snap(entry+side*target,tick,side>0)
    mark=D(p.get('markPrice','0')); liq=D(p.get('liquidationPrice','0'))
    if sl<=0 or tp<=0 or (liq>0 and (sl-liq)*side<=0):raise ValueError('SL beyond liquidation')
    ex='SELL' if side>0 else 'BUY'
    existing={a.get('clientAlgoId'):a for a in algos(api,s)}
    for label,typ,price in [('SL','STOP_MARKET',sl),('TP','TAKE_PROFIT_MARKET',tp)]:
        cid=st['cid']+'-'+label
        if cid in existing:continue
        if not position(api,s):return
        api.post('/fapi/v1/algoOrder',symbol=s,algoType='CONDITIONAL',side=ex,type=typ,triggerPrice=fmt(price),closePosition='true',workingType='CONTRACT_PRICE',clientAlgoId=cid)
        log('PROTECT',s,f'{label} {price}')
    if position(api,s):
        ids={a.get('clientAlgoId') for a in algos(api,s)}
        if not {st['cid']+'-SL',st['cid']+'-TP'}<=ids:raise APIError('PROTECT','not both acknowledged')

def journal(api,s,st):
    # Actual executions from exchange, including commissions; dedup by trade ID on each append.
    p=ROOT/'fills.csv'; known=set()
    if p.exists():
        with p.open(newline='',encoding='utf-8') as f:known={(x['symbol'],x['id']) for x in csv.DictReader(f)}
    rows=api.get('/fapi/v1/userTrades',symbol=s,startTime=st['signal'],endTime=api.clock(),limit=1000)
    cols=['symbol','id','orderId','time','side','price','qty','realizedPnl','commission','commissionAsset','maker']
    new=not p.exists()
    with p.open('a',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=cols,extrasaction='ignore')
        if new:w.writeheader()
        for row in rows:
            if (s,str(row['id'])) not in known:w.writerow(row)

class Bot:
    def __init__(self,api,f,st):self.api=api;self.f=f;self.state=st
    def put(self,s,value):self.state['active'][s]=value;save(self.state)
    def reconcile(self,s,stopping=False):
        api=self.api; st=self.state['active'].get(s); p=position(api,s); oo=orders(api,s); aa=algos(api,s)
        if not st:
            if p or oo or aa:raise ValueError(f'{s}: unmanaged position/order; close or cancel manually in DEMO')
            return
        if any(o.get('clientOrderId') not in (st['cid'],st['cid']+'-X') for o in oo) or any(a.get('clientAlgoId') not in (st['cid']+'-SL',st['cid']+'-TP') for a in aa):raise ValueError(f'{s}: foreign order; do not mix manual trades')
        t=api.clock(); o=query(api,s,st['cid']); deadline=stopping or t>=st['expiry'] or session(t) is None
        if o and o['status'] in ('NEW','PARTIALLY_FILLED') and (deadline or p):
            o=cancel_entry(api,s,st); p=position(api,s)
        if p:
            if not st.get('filled_at'):
                st['filled_at']=int(o.get('updateTime',t)) if o else t
                # If cancellation was after a partial fill, conservatively use order creation time.
                if o and o.get('status')!='FILLED':st['filled_at']=int(o.get('time',st['signal']))
                self.put(s,st);log('FILL',s,f'qty={p["positionAmt"]} entry={p["entryPrice"]}')
            if stopping or st.get('exit_requested') or t>=st['filled_at']+HOLD or t>=st['session_end'] or session(t) is None:
                st['exit_requested']=True; self.put(s,st); close_position(api,s,p,st);return
            try:protect(api,s,p,st,self.f[s])
            except (APIError,ValueError) as e:
                log('PROTECTION_ERROR',s,str(e)); st['exit_requested']=True;self.put(s,st)
                p=position(api,s)
                if p:close_position(api,s,p,st)
                raise
            return
        if o and o['status'] in ('NEW','PARTIALLY_FILLED'):return
        # If the placement result was unknown, wait until expiration before forgetting ID.
        if o is None and not deadline and not st.get('filled_at'):return
        if orders(api,s):return
        owned_cleanup(api,s,st); journal(api,s,st); self.put(s,None);log('CYCLE_DONE',s)
    def scan(self,s,t):
        api=self.api
        if self.state['active'].get(s):return
        end=session(t)
        if not end:return
        b=t//BAR*BAR
        if b<=self.state['last'].get(s,0) or t-b>60_000 or session(b) is None:return
        sig,detail=signal(api,s,b,self.f[s]['tick']);log('SIGNAL' if sig else 'NO_SIGNAL',s,detail)
        self.state['last'][s]=b;save(self.state)
        if not sig:return
        w,a=wallet(api); budget=BUDGET+w-self.state['wallet_start']; used=sum(MARGIN for x in self.state['active'].values() if x)
        if min(budget-used,a)<MARGIN+10:log('SKIP_BUDGET',s);return
        f=self.f[s]; qty=snap(D(MARGIN*SYMBOLS[s])/D(sig['signal_price']),f['step']); ep=D(sig['entry'])
        if qty<D(f['minqty']) or qty*ep<D(f['minnotional']):log('SKIP_SIZE',s);return
        # Do not send a marketable limit, even though GTX is a second safeguard.
        book=api.public('/fapi/v1/ticker/bookTicker',symbol=s)
        if (sig['side']==1 and ep>=D(book['askPrice'])) or (sig['side']==-1 and ep<=D(book['bidPrice'])):log('SKIP_MARKETABLE',s);return
        st={**sig,'cid':f'V122-{s[:4]}-{b//1000}','expiry':min(b+WAIT,end),'session_end':end,'qty':fmt(qty)}
        if api.clock()>=st['expiry']:return
        self.put(s,st) # persist before sending; no blind retry after timeout
        try:
            o=api.post('/fapi/v1/order',symbol=s,side='BUY' if sig['side']==1 else 'SELL',type='LIMIT',timeInForce='GTX',quantity=fmt(qty),price=fmt(ep),newClientOrderId=st['cid'])
            log('ENTRY_SENT',s,f'{st["cid"]} {fmt(qty)} @ {ep} {o.get("status")}')
        except APIError as e:log('ENTRY_RESPONSE_ERROR',s,str(e));raise
    def run(self):
        # A failure stops new entries for this cycle, but reconciliation still runs for both symbols.
        synced=self.api.clock()
        while True:
            stopping=(ROOT/'STOP').exists()
            ok=True
            for s in SYMBOLS:
                try:self.reconcile(s,stopping)
                except (APIError,ValueError,KeyError) as e:log('RECONCILE_ERROR',s,str(e));ok=False
            if stopping and ok and not any(self.state['active'].values()):
                log('STOP_COMPLETE',detail='No managed positions or orders remain'); (ROOT/'STOP').unlink(missing_ok=True);return
            if ok and not stopping:
                t=self.api.clock()
                if t-synced>300_000:
                    try:self.api.sync();synced=self.api.clock()
                    except APIError as e:log('CLOCK_ERROR',detail=str(e));time.sleep(15);continue
                for s in SYMBOLS:
                    try:self.scan(s,t)
                    except (APIError,ValueError,KeyError) as e:log('SCAN_ERROR',s,str(e));break
            time.sleep(3 if ok else 15)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--trade',action='store_true');args=parser.parse_args()
    print('V12.2 | BINANCE DEMO ONLY |', 'DEMO ORDERS ENABLED' if args.trade else 'READ ONLY')
    # Server mode: keys come from environment (systemd EnvironmentFile), never from files in this folder.
    key=os.environ.get('V122_API_KEY','').strip(); secret=os.environ.get('V122_API_SECRET','').strip()
    service=bool(key and secret)
    if not service:
        if not sys.stdin.isatty():raise ValueError('interactive terminal required')
        key=getpass.getpass('Demo API Key: ').strip(); secret=getpass.getpass('Demo Secret Key: ').strip()
    if not all(re.fullmatch('[A-Za-z0-9]{32,128}',x) for x in (key,secret)):raise ValueError('invalid HMAC key format')
    api=API(key,secret);api.sync();w,a=wallet(api);log('AUTH_OK',detail=f'USDT wallet={w} available={a}')
    if api.get('/fapi/v1/positionSide/dual')['dualSidePosition'] not in (False,'false'):raise ValueError('set One-way mode in demo manually')
    if api.get('/fapi/v1/multiAssetsMargin')['multiAssetsMargin'] not in (False,'false'):raise ValueError('set Single-Asset mode in demo manually')
    f=filters(api);st=json.loads(STATE.read_text()) if STATE.exists() else {'wallet_start':w,'last':{},'active':{}}
    for s in SYMBOLS:
        if not st['active'].get(s) and (position(api,s) or orders(api,s) or algos(api,s)):raise ValueError(f'{s}: unmanaged open position/order')
        if not st['active'].get(s):
            t=api.clock()//BAR*BAR
            try:
                sig,detail=signal(api,s,t,f[s]['tick']);log('HISTORY_OK',s,detail)
            except ValueError as e:
                log('HISTORY_WARNING',s,str(e))
                if session(api.clock()) is not None and not (ROOT/'STOP').exists():raise
    log('SESSION',detail=f'London open={session(api.clock()) is not None}')
    if not args.trade:print('CHECK OK. No orders or account changes.');return
    if service:
        if os.environ.get('V122_CONFIRM')!='DEMO':raise ValueError('set V122_CONFIRM=DEMO to enable virtual orders')
    elif input('Type DEMO to enable virtual orders: ').strip()!='DEMO':return
    # Atomic lock: do not run two instances. A lock whose PID is gone is stale (crash/kill) and is removed.
    lock=ROOT/'running.lock'
    if lock.exists():
        try:pid=int(lock.read_text().strip());os.kill(pid,0);alive=True
        except ProcessLookupError:alive=False
        except (ValueError,PermissionError):alive=True
        if not alive:lock.unlink(missing_ok=True);log('STALE_LOCK_REMOVED',detail=f'pid={pid}')
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        os.write(fd,str(os.getpid()).encode());os.close(fd)
        for s in SYMBOLS:
            if not st['active'].get(s):configure(api,s)
        # Do not replay a signal at startup. Existing positions are reconciled first.
        for s in SYMBOLS:st['last'][s]=max(st['last'].get(s,0),api.clock()//BAR*BAR)
        save(st);log('BOT_STARTED',detail='Waiting for next closed 30m candle. Do not trade manually on these symbols.')
        Bot(api,f,st).run()
    finally:
        lock.unlink(missing_ok=True)
        print('STOPPED. Demo orders/positions may remain. Inspect Binance Demo; SL/TP may remain active.')

def on_term(*_):raise KeyboardInterrupt

if __name__=='__main__':
    sig_mod.signal(sig_mod.SIGTERM,on_term)  # systemctl stop -> clean exit, lock removed
    try:main()
    except (KeyboardInterrupt,EOFError):print('Stopped by user. Inspect Binance Demo positions and orders.')
    except (APIError,ValueError,KeyError,FileExistsError,AssertionError) as e:print('STOP:',str(e));sys.exit(1)
