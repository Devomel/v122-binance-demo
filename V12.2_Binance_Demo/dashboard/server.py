"""V12.2 dashboard backend. READ-ONLY: never places, changes or cancels orders.

Reads the bot's files (events.csv, fills.csv, state.json) and polls Binance Demo
read-only endpoints in the background: mark prices every 3 s, account every 5 s.
Browsers get changes pushed over Server-Sent Events (/api/stream), so page views
never hit the exchange. Listens on 127.0.0.1 only; HTTPS/password come from Caddy.
"""
import copy, csv, json, os, re, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOT = Path(os.environ.get('V122_ROOT', HERE.parent)).resolve()
DATA = Path(os.environ.get('V122_DASH_DATA', HERE / 'data')).resolve()
HOST, PORT = os.environ.get('V122_DASH_HOST', '127.0.0.1'), int(os.environ.get('V122_DASH_PORT', '8080'))
ACCOUNT_POLL, MARK_POLL, SNAPSHOT = 5, 3, 300  # seconds

sys.path.insert(0, str(BOT))
import v122_demo as bot  # noqa: E402  (reuses signed API client, symbols, calendar)

CACHE = {'exchange': None, 'error': None, 'updated': 0, 'marks': {}}
LOCK = threading.Lock()
COND = threading.Condition()
VER = {'live': 0, 'files': 0}


def bump(kind):
    with COND:
        VER[kind] += 1; COND.notify_all()


# ---------- exchange (read-only) ----------
def poll_account(api, managed):
    """Few, cheap calls: one positionRisk for all symbols; orders only where the bot has a cycle or a position
    (the bot refuses to run with foreign orders, so other symbols cannot have any)."""
    bal = next(x for x in api.get('/fapi/v3/balance') if x['asset'] == 'USDT')
    out = {'wallet': float(bal['balance']), 'available': float(bal['availableBalance']), 'symbols': {}}
    live = {p['symbol']: p for p in api.get('/fapi/v3/positionRisk') if float(p['positionAmt']) != 0}
    for s in bot.SYMBOLS:
        p = live.get(s)
        busy = p is not None or s in managed
        oo = api.get('/fapi/v1/openOrders', symbol=s) if busy else []
        aa = api.get('/fapi/v1/openAlgoOrders', symbol=s) if busy else []
        out['symbols'][s] = {
            'mark': float(p['markPrice']) if p and p.get('markPrice') else None,
            'position': None if not p else {
                'amt': float(p['positionAmt']), 'entry': float(p['entryPrice']),
                'upnl': float(p.get('unRealizedProfit') or 0), 'liq': float(p.get('liquidationPrice') or 0)},
            'orders': [{'cid': o.get('clientOrderId'), 'side': o['side'], 'type': o['type'],
                        'price': float(o['price']), 'qty': float(o['origQty']), 'filled': float(o['executedQty']),
                        'status': o['status'], 'time': o.get('time')} for o in oo],
            'algos': [{'cid': a.get('clientAlgoId'), 'side': a.get('side'), 'type': a.get('orderType') or a.get('type'),
                       'trigger': float(a.get('triggerPrice') or 0)} for a in aa],
        }
    return out


def managed_symbols():
    try: return {k for k, v in json.loads((BOT / 'state.json').read_text()).get('active', {}).items() if v}
    except Exception: return set()


def exchange_view():
    """Account snapshot merged with the freshest mark prices; uPnL recomputed from mark."""
    with LOCK:
        ex, marks = copy.deepcopy(CACHE['exchange']), dict(CACHE['marks'])
    if not ex: return None
    total = 0.0
    for s, v in ex['symbols'].items():
        if s in marks: v['mark'] = marks[s]
        p = v['position']
        if p and v['mark']:
            p['upnl'] = p['amt'] * (v['mark'] - p['entry'])
            total += p['upnl']
    ex['unrealized'] = total
    return ex


def make_api():
    key, secret = os.environ.get('V122_API_KEY', ''), os.environ.get('V122_API_SECRET', '')
    return bot.API(key, secret) if key and secret else None


def account_loop():
    api = make_api(); last_snap, synced = 0, 0
    DATA.mkdir(parents=True, exist_ok=True)
    while True:
        if api is None:
            with LOCK: CACHE.update(error='no API keys in environment', updated=time.time())
            bump('live'); time.sleep(30); continue
        try:
            if time.time() - synced > 600: api.sync(); synced = time.time()
            ex = poll_account(api, managed_symbols())
            with LOCK: CACHE.update(exchange=ex, error=None, updated=time.time())
            if time.time() - last_snap >= SNAPSHOT:
                append_balance(exchange_view()); last_snap = time.time(); bump('files')
        except Exception as e:  # keep serving last good snapshot
            with LOCK: CACHE.update(error=f'{type(e).__name__}: {e}')
        bump('live')
        time.sleep(ACCOUNT_POLL)


def mark_loop():
    api = make_api() or bot.API('', '')
    while True:
        try:
            rows = api.public('/fapi/v1/premiumIndex')  # all symbols in one call
            marks = {r['symbol']: float(r['markPrice']) for r in rows if r['symbol'] in bot.SYMBOLS}
            with LOCK:
                changed = marks != CACHE['marks']; CACHE['marks'] = marks
            if changed: bump('live')
        except Exception:
            pass  # account loop reports connectivity problems
        time.sleep(MARK_POLL)


def files_loop():
    """Push a full refresh whenever the bot writes events/fills/state."""
    paths = [BOT / 'events.csv', BOT / 'fills.csv', BOT / 'state.json']
    last = None
    while True:
        sig = tuple((p.stat().st_mtime_ns, p.stat().st_size) if p.exists() else None for p in paths)
        if last is not None and sig != last: bump('files')
        last = sig; time.sleep(1)


def append_balance(ex):
    p = DATA / 'balance.csv'; new = not p.exists()
    with p.open('a', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        if new: w.writerow(['ms', 'wallet', 'unrealized'])
        w.writerow([int(time.time() * 1000), f"{ex['wallet']:.4f}", f"{ex['unrealized']:.4f}"])


# ---------- bot files ----------
def read_csv(p):
    if not p.exists(): return []
    with p.open(newline='', encoding='utf-8') as f: return list(csv.DictReader(f))


def iso_ms(t):
    import datetime as dt
    return int(dt.datetime.fromisoformat(t).timestamp() * 1000)


NUM = re.compile(r'(\w+%?)=(-?[\d.]+)')


def no_signal_reason(detail):
    """Explain a NO_SIGNAL from the logged indicators (same thresholds as v122_demo.evaluate)."""
    v = {k: float(x) for k, x in NUM.findall(detail)}
    if not {'RSI', 'ATR%', 'trend90', 'trend6h'} <= v.keys(): return ''
    atr, rsi, t90, t6 = v['ATR%'], v['RSI'], v['trend90'], v['trend6h']
    if not 0.15 <= atr <= 2: return f'ATR {atr:.2f}% поза 0.15–2%'
    if t90 > 0 and t6 > 0:
        return f'RSI {rsi:.0f} поза 31–52 (long)' if not 31 <= rsi <= 52 else 'Long-тренд: немає відкату до EMA20 або підтвердження свічки, чи стоп поза 0.2–3%'
    if t90 < 0 and t6 < 0:
        return f'RSI {rsi:.0f} поза 48–69 (short)' if not 48 <= rsi <= 69 else 'Short-тренд: немає відкату до EMA20 або підтвердження свічки, чи стоп поза 0.2–3%'
    return 'Тренди 90m і 6h різнонаправлені'


def build_trades(fills, events):
    """Group exchange fills into round trips (flat -> position -> flat) per symbol."""
    prot = {}  # symbol -> list of (ms, SL, TP)
    exits = {}
    for e in events:
        if e['event'] == 'PROTECT':
            m = re.match(r'(SL|TP) ([\d.]+)', e['detail'])
            if m: prot.setdefault(e['symbol'], []).append((iso_ms(e['utc']), m[1], float(m[2])))
        if e['event'] == 'EXIT_SENT': exits.setdefault(e['symbol'], []).append(iso_ms(e['utc']))
    trades = []
    by_sym = {}
    for f in fills: by_sym.setdefault(f['symbol'], []).append(f)
    for s, rows in by_sym.items():
        rows.sort(key=lambda r: (int(r['time']), int(r['id'])))
        pos, cur = 0.0, None
        for r in rows:
            q = float(r['qty']) * (1 if r['side'] == 'BUY' else -1)
            if cur is None:
                cur = {'symbol': s, 'side': 'LONG' if q > 0 else 'SHORT', 'open': int(r['time']),
                       'in_q': 0.0, 'in_v': 0.0, 'out_q': 0.0, 'out_v': 0.0, 'pnl': 0.0, 'fee': 0.0, 'fee_other': False}
            opening = (q > 0) == (cur['side'] == 'LONG')
            k = 'in' if opening else 'out'
            cur[k + '_q'] += abs(q); cur[k + '_v'] += abs(q) * float(r['price'])
            cur['pnl'] += float(r['realizedPnl'])
            if r['commissionAsset'] == 'USDT': cur['fee'] += float(r['commission'])
            else: cur['fee_other'] = True
            pos += q
            if abs(pos) < 1e-12:
                cur['close'] = int(r['time']); trades.append(cur); cur = None; pos = 0.0
    out = []
    for t in sorted(trades, key=lambda x: x['close']):
        entry = t['in_v'] / t['in_q']; exitp = t['out_v'] / t['out_q'] if t['out_q'] else entry
        sl = tp = None
        for ms, lab, px in prot.get(t['symbol'], []):
            if t['open'] - 60_000 <= ms <= t['close']:
                if lab == 'SL': sl = px
                else: tp = px
        net = t['pnl'] - t['fee']
        risk = abs(entry - sl) * t['in_q'] if sl else None
        timed = any(t['open'] <= ms <= t['close'] + 60_000 for ms in exits.get(t['symbol'], []))
        if timed: reason = 'Час / STOP'
        elif tp and abs(exitp - tp) <= tp * 0.002: reason = 'TP'
        elif sl and abs(exitp - sl) <= sl * 0.002: reason = 'SL'
        else: reason = 'Інше'
        out.append({'symbol': t['symbol'], 'side': t['side'], 'open': t['open'], 'close': t['close'],
                    'qty': t['in_q'], 'entry': entry, 'exit': exitp, 'sl': sl, 'tp': tp,
                    'pnl': t['pnl'], 'fee': t['fee'], 'net': net, 'r': net / risk if risk else None,
                    'reason': reason, 'fee_other': t['fee_other']})
    return out


def stats(trades):
    n = len(trades); wins = [t for t in trades if t['net'] > 0]; losses = [t for t in trades if t['net'] <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for t in trades:
        eq += t['net']; peak = max(peak, eq); dd = min(dd, eq - peak)
    rs = [t['r'] for t in trades if t['r'] is not None]
    gl = -sum(t['net'] for t in losses)
    return {'trades': n, 'wins': len(wins), 'winrate': len(wins) / n if n else None,
            'net': sum(t['net'] for t in trades), 'fees': sum(t['fee'] for t in trades),
            'avg_r': sum(rs) / len(rs) if rs else None,
            'profit_factor': (sum(t['net'] for t in wins) / gl) if gl > 0 else None,
            'max_dd': dd}


_SVC = {'t': 0, 'v': None}


def service_info():
    if time.time() - _SVC['t'] < 5: return _SVC['v']
    _SVC.update(t=time.time(), v=_service_info()); return _SVC['v']


def _service_info():
    if os.environ.get('V122_NO_SYSTEMD'): return {'active': 'unknown'}
    try:
        r = subprocess.run(['systemctl', 'show', 'v122', '-p', 'ActiveState,SubState,NRestarts,ActiveEnterTimestamp'],
                           capture_output=True, text=True, timeout=5)
        kv = dict(l.split('=', 1) for l in r.stdout.strip().splitlines() if '=' in l)
        return {'active': kv.get('ActiveState', 'unknown'), 'sub': kv.get('SubState'),
                'restarts': int(kv.get('NRestarts') or 0), 'since': kv.get('ActiveEnterTimestamp')}
    except Exception:
        return {'active': 'unknown'}


def session_info(now_ms):
    end = bot.session(now_ms)
    info = {'open': end is not None, 'close_ms': end, 'next_bar_ms': (now_ms // bot.BAR + 1) * bot.BAR}
    if end is None:
        try:
            import pandas as pd
            nxt = bot.CAL.next_open(pd.Timestamp(now_ms, unit='ms', tz='UTC'))
            info['next_open_ms'] = int(nxt.timestamp() * 1000)
        except Exception: pass
    return info


SIGNAL_EVENTS = {'SIGNAL', 'NO_SIGNAL', 'SKIP_BUDGET', 'SKIP_SIZE', 'SKIP_MARKETABLE', 'ENTRY_SENT', 'FILL',
                 'PROTECT', 'EXIT_SENT', 'CYCLE_DONE'}


def live():
    now = int(time.time() * 1000)
    with LOCK: err, upd = CACHE['error'], CACHE['updated']
    return {'now': now, 'exchange': exchange_view(), 'exchange_error': err,
            'exchange_updated': int(upd * 1000) if upd else None,
            'service': service_info(), 'session': session_info(now)}


def snapshot():
    now = int(time.time() * 1000)
    events = read_csv(BOT / 'events.csv')
    fills = read_csv(BOT / 'fills.csv')
    try: state = json.loads((BOT / 'state.json').read_text())
    except Exception: state = None
    trades = build_trades(fills, events)
    feed = []
    for e in events:
        if e['event'] not in SIGNAL_EVENTS: continue
        item = {'ms': iso_ms(e['utc']), 'event': e['event'], 'symbol': e['symbol'], 'detail': e['detail']}
        if e['event'] == 'NO_SIGNAL': item['reason'] = no_signal_reason(e['detail'])
        feed.append(item)
    problems = [{'ms': iso_ms(e['utc']), 'event': e['event'], 'symbol': e['symbol'], 'detail': e['detail']}
                for e in events if re.search(r'ERROR|WARNING|STALE|STOP', e['event'])]
    starts = [iso_ms(e['utc']) for e in events if e['event'] == 'BOT_STARTED']
    last_scan = max((x['ms'] for x in feed if x['event'] in ('SIGNAL', 'NO_SIGNAL')), default=None)
    balance = [{'ms': int(r['ms']), 'wallet': float(r['wallet']), 'unrealized': float(r['unrealized'])}
               for r in read_csv(DATA / 'balance.csv')]
    active = {s: v for s, v in (state or {}).get('active', {}).items() if v} if state else {}
    return {**live(),
        'symbols': list(bot.SYMBOLS), 'leverage': bot.SYMBOLS,
        'wallet_start': (state or {}).get('wallet_start'), 'budget': bot.BUDGET, 'margin': bot.MARGIN,
        'active': active, 'hold_ms': bot.HOLD, 'wait_ms': bot.WAIT,
        'trades': trades, 'stats': stats(trades), 'balance': balance[-5000:],
        'feed': feed[-400:], 'problems': problems[-100:],
        'bot_started': starts[-1] if starts else None, 'last_scan': last_scan,
        'last_event': iso_ms(events[-1]['utc']) if events else None,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path in ('/', '/index.html'):
            self.send(200, (HERE / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        elif path == '/api/snapshot':
            try: self.send(200, json.dumps(snapshot()).encode(), 'application/json')
            except Exception as e: self.send(500, json.dumps({'error': str(e)}).encode(), 'application/json')
        elif path == '/api/stream':
            self.stream()
        elif path == '/healthz':
            self.send(200, b'ok', 'text/plain')
        else:
            self.send(404, b'not found', 'text/plain')


    def stream(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()

        def send(kind, payload):
            self.wfile.write(f'event: {kind}\ndata: {json.dumps(payload)}\n\n'.encode()); self.wfile.flush()
        try:
            with COND: seen = dict(VER)
            send('full', snapshot())
            last_full = time.time()
            while True:
                with COND:
                    COND.wait_for(lambda: VER != seen, timeout=15)
                    cur = dict(VER)
                if cur['files'] != seen['files'] or time.time() - last_full > 60:
                    send('full', snapshot()); last_full = time.time()
                elif cur['live'] != seen['live']:
                    send('live', live())
                else:
                    self.wfile.write(b': ping\n\n'); self.wfile.flush()
                seen = cur
                time.sleep(0.25)  # coalesce bursts (mark + account updates)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


if __name__ == '__main__':
    for fn in (account_loop, mark_loop, files_loop):
        threading.Thread(target=fn, daemon=True).start()
    print(f'dashboard on http://{HOST}:{PORT}  bot={BOT}', flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
