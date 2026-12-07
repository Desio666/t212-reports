#!/usr/bin/env python3
"""
T212 账户与行情快照（云端定时任务使用）。只发 GET 请求，不下单，不修改任何东西。
Trading 212 的凭证由环境代理自动注入，本脚本不读取、不打印任何密钥。

用法（在仓库根目录运行）：
  python3 tools/snapshot.py [--since <时间>] [--watch 代码,代码,...]

  --since  列出这个时间之后的成交、撤单和资金流水（伦敦时间）。可以写：
             YYYY-MM-DD（当天 00:00）或 "YYYY-MM-DD HH:MM"；
             latest:<报告类型>，例如 latest:夜间复盘，表示该类最新一份报告的时间，再往前多取 30 分钟。
           不写时等于 latest:日报（上一份每日报告）。
  --watch  额外观察的 Yahoo 代码，例如 MSFT,AMZN,NVDA,TSM,AMD,VWRL.L,NQ=F。
           持仓和挂单涉及的标的、^NDX、GBPUSD=X 会自动加入；持有 IB1T 时自动加入 BTC-USD。
  --only-market  只取 --watch 里这些代码的行情，不调用 Trading 212（用于补查个别标的）。

数据：
  Trading 212：账户汇总、持仓、挂单、历史订单、资金流水，共 5 个 GET（历史订单较多时会翻页）。
    普通接口之间间隔至少 2 秒，历史订单接口前后间隔至少 10 秒，遇到 429 会等待后重试。
  Yahoo Finance 图表接口：1 年日线；美股另取最近一个交易日的 5 分钟线（含盘前盘后）。
    Yahoo 没有美股夜盘（美东 20:00 至次日 04:00）的数据，夜盘价以 Trading 212 持仓的 currentPrice 为准。

口径：
  RSI(14) 用 Wilder 平滑法，基于 1 年日线。“收盘 RSI”只用正式收盘价；“实时 RSI”是在正式收盘价序列后面
  加上实时价（盘中未收盘的当日价格、盘前盘后价或夜盘价）。SMA20/50/200 只用正式收盘价。
  高点、低点用日线最高价、最低价（与以往报告的“60 日最高价”一致）；回撤 = 最新正式收盘价相对该高点。
  主账户 = 持仓市值 + 可用现金 + 挂单占用 + 饼图现金；消费 pot = 总资产 − 主账户。
  纳指备用金：本轮起点 = 2026-12-01 与 XNAQ 最近一次创 60 日新高（按最高价）的日期中较晚者；
  本轮起点以来每笔不少于 £5 的 XNAQ 买入计入已动用金额（含 AUTOINVEST 手动饼图投入）；
  低于 £5 的 XNAQ 买入视为卡消费返现自动投入，单独列出，不计入。
  任何一项取数失败都会写明“获取失败”，不会用估计值补位。Trading 212 失败时以状态码 1 退出。
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True   # 不在仓库里留下 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LON = ZoneInfo('Europe/London')
NY = ZoneInfo('America/New_York')
T212_HOST = 'https://live.trading212.com'
T212_BASE = T212_HOST + '/api/v0'
RESERVE = 200.0
RESERVE_FLOOR = datetime(2026, 12, 1, tzinfo=LON)
CASHBACK_MAX = 5.0
SINCE_OVERLAP = timedelta(minutes=30)
MAX_HISTORY_PAGES = 5
WEEKDAY = '一二三四五六日'
# 美股科技个股名单（XNAQ 另算）；名单外的美股会单独列出，由报告判断是否属于科技股
US_TECH = {'MSFT', 'AMZN', 'NVDA', 'TSM', 'AMD', 'ANT', 'AAPL', 'GOOGL', 'GOOG', 'META', 'AVGO',
           'ORCL', 'CRM', 'ADBE', 'NFLX', 'PLTR', 'INTC', 'QCOM', 'MU', 'ASML', 'ARM', 'SMCI', 'IBM',
           'CSCO', 'SHOP', 'UBER', 'SNOW', 'NOW', 'PANW', 'CRWD', 'TXN', 'AMAT', 'LRCX', 'KLAC'}
EXCHANGE_SUFFIX = {'l': '.L', 'd': '.DE', 'p': '.PA', 'a': '.AS', 'm': '.MI', 'e': '.MC', 's': '.SW'}


# ---------- 通用 ----------

def curl(url, ua=False, timeout=25):
    cmd = ['curl', '-sS', '--max-time', str(timeout), '-w', '\n%{http_code}']
    if ua:
        cmd += ['-A', 'Mozilla/5.0']
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return None, '超时'
    if p.returncode != 0:
        lines = p.stderr.strip().splitlines()
        return None, (lines[-1] if lines else 'curl 错误')[:160]
    body, _, code = p.stdout.rpartition('\n')
    return code, body


def parse_ts(s):
    if not s:
        return None
    s = s.replace('Z', '+00:00')
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def lon(dt, fmt='%m-%d %H:%M'):
    return dt.astimezone(LON).strftime(fmt) if dt else '时间不详'


def money(x):
    return '—' if x is None else '{:,.2f}'.format(x)


def smoney(x):
    return '—' if x is None else ('+' if x >= 0 else '−') + '{:,.2f}'.format(abs(x))


def pct(x, signed=True):
    if x is None:
        return '—'
    if not signed:
        return '%.2f%%' % (x * 100)
    return ('+' if x >= 0 else '−') + '%.2f%%' % abs(x * 100)


def price(x):
    """100 以上保留 2 位小数，10 到 100 最多 3 位，10 以下最多 4 位（去掉多余的 0，至少 2 位）。"""
    if x is None:
        return '—'
    digits = 2 if abs(x) >= 100 else (3 if abs(x) >= 10 else 4)
    s = '{:,.{}f}'.format(x, digits).rstrip('0')
    return s + '0' * max(0, 2 - len(s.split('.')[1]))


def day(d):
    return '%s 周%s' % (d.strftime('%m-%d'), WEEKDAY[d.weekday()])


def base_name(t212_ticker):
    if t212_ticker.endswith('_US_EQ'):
        return t212_ticker[:-6]
    if t212_ticker.endswith('_EQ') and len(t212_ticker) > 4 and t212_ticker[-4] in EXCHANGE_SUFFIX:
        return t212_ticker[:-4]
    return t212_ticker


def yahoo_symbol(t212_ticker):
    if t212_ticker.endswith('_US_EQ'):
        return t212_ticker[:-6].replace('_', '-')
    if t212_ticker.endswith('_EQ') and len(t212_ticker) > 4 and t212_ticker[-4] in EXCHANGE_SUFFIX:
        return t212_ticker[:-4] + EXCHANGE_SUFFIX[t212_ticker[-4]]
    return None


def convert(value, from_cur, to_cur):
    """英镑与便士之间换算（GBX 与 GBp 都是便士）；其他货币原样返回。"""
    if value is None:
        return None
    pence = ('GBX', 'GBp')
    if from_cur in pence and to_cur == 'GBP':
        return value / 100
    if from_cur == 'GBP' and to_cur in pence:
        return value * 100
    return value


# ---------- Trading 212 ----------

class T212:
    def __init__(self):
        self.last = 0.0
        self.last_was_history = False

    def get(self, path, history=False):
        url = (T212_HOST + path) if path.startswith('/api/') else (T212_BASE + path)
        short = path.split('?')[0]
        for attempt in range(4):
            gap = 10.0 if (history or self.last_was_history) else 2.0
            wait = self.last + gap - time.time()
            if wait > 0:
                time.sleep(wait)
            code, body = curl(url)
            self.last = time.time()
            self.last_was_history = history
            if code == '200':
                return json.loads(body)
            if code == '429' and attempt < 3:
                time.sleep(15 * (attempt + 1))
                continue
            if code is None:
                raise RuntimeError('%s 请求失败：%s' % (short, body))
            raise RuntimeError('%s 返回 HTTP %s：%s' % (short, code, body[:160].replace('\n', ' ')))
        raise RuntimeError('%s 多次返回 429（请求过于频繁）' % short)


# ---------- Yahoo ----------

def yahoo_chart(sym, query):
    err = None
    for host in ('query1', 'query2'):
        url = 'https://%s.finance.yahoo.com/v8/finance/chart/%s?%s' % (
            host, urllib.parse.quote(sym, safe=''), query)
        code, body = curl(url, ua=True)
        if code == '200':
            try:
                result = json.loads(body)['chart']['result']
                if result:
                    return result[0], None
                err = '无数据'
            except (ValueError, KeyError, TypeError):
                err = '返回内容无法解析'
        else:
            err = ('HTTP %s' % code) if code else body
    return None, err


def fetch_symbol(sym, want_extended):
    daily, err = yahoo_chart(sym, 'range=1y&interval=1d')
    ext = None
    if daily is not None and want_extended:
        ext, _ = yahoo_chart(sym, 'range=1d&interval=5m&includePrePost=true')
    return sym, daily, err, ext


def daily_bars(chart, now_ts):
    meta = chart.get('meta') or {}
    tz = ZoneInfo(meta.get('exchangeTimezoneName') or 'UTC')
    ts = chart.get('timestamp') or []
    q = ((chart.get('indicators') or {}).get('quote') or [{}])[0]
    closes, highs, lows, opens = q.get('close') or [], q.get('high') or [], q.get('low') or [], q.get('open') or []
    by_date = {}
    for i, t in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        h = highs[i] if i < len(highs) and highs[i] is not None else c
        lo = lows[i] if i < len(lows) and lows[i] is not None else c
        o = opens[i] if i < len(opens) and opens[i] is not None else c
        by_date[datetime.fromtimestamp(t, tz).date()] = {'t': t, 'c': c, 'h': h, 'l': lo, 'o': o}
    bars = [dict(by_date[d], d=d) for d in sorted(by_date)]
    regular = (meta.get('currentTradingPeriod') or {}).get('regular') or {}
    partial = None
    if bars and regular.get('start') and regular.get('end') and bars[-1]['t'] >= regular['start'] - 6 * 3600:
        if now_ts < regular['start']:
            bars.pop()                    # 开盘前的占位数据
        elif now_ts < regular['end']:
            partial = bars.pop()          # 盘中尚未收盘的当日 K 线
    return meta, bars, partial


def extended_last(chart, after_ts):
    """最近一个交易日 5 分钟线（含盘前盘后）里最后一个价格，只取正式收盘之后的。"""
    if not chart:
        return None
    ts = chart.get('timestamp') or []
    closes = (((chart.get('indicators') or {}).get('quote') or [{}])[0]).get('close') or []
    for i in range(len(ts) - 1, -1, -1):
        if i < len(closes) and closes[i] is not None:
            return (closes[i], ts[i]) if ts[i] > after_ts else None
    return None


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gain += max(d, 0)
        loss += max(-d, 0)
    ag, al = gain / n, loss / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def analyse(sym, chart, ext_chart, now_ts):
    meta, bars, partial = daily_bars(chart, now_ts)
    if len(bars) < 2:
        return {'sym': sym, 'error': '日线数据不足'}
    closes = [b['c'] for b in bars]
    last, prev = bars[-1], bars[-2]
    a = {'sym': sym, 'cur': meta.get('currency') or '', 'last': last, 'chg': last['c'] / prev['c'] - 1,
         'n': len(bars), 'rsi': rsi(closes), 'closes': closes, 'live': None, 'live_src': '', 'live_ts': None}
    if partial:
        a['live'], a['live_src'], a['live_ts'] = partial['c'], 'Yahoo 盘中', meta.get('regularMarketTime')
    else:
        regular = (meta.get('currentTradingPeriod') or {}).get('regular') or {}
        session_end = max(last['t'] + 6.5 * 3600, 0)
        ext = extended_last(ext_chart, session_end)
        if ext and regular:
            a['live'], a['live_src'], a['live_ts'] = ext[0], 'Yahoo 盘前盘后', ext[1]
    for n in (20, 50, 200):
        a['sma%d' % n] = sma(closes, n)
    # 连续收在 SMA20 上方或下方的天数
    streak, side = 0, None
    for k in range(len(closes) - 1, 18, -1):
        s20 = sum(closes[k - 19:k + 1]) / 20
        this = closes[k] > s20
        if side is None:
            side = this
        if this != side:
            break
        streak += 1
    a['streak'], a['above'] = streak, side

    def window(n):
        w = bars[-n:]
        hi = max(w, key=lambda b: b['h'])
        lo = min(w, key=lambda b: b['l'])
        return hi['h'], hi['d'], lo['l'], lo['d']
    for n in (5, 20, 60):
        a['w%d' % n] = window(n) if len(bars) >= n else None
    a['w52'] = window(len(bars))
    # 最近一次创 60 日新高（按最高价）的日期
    a['new60'] = None
    for k in range(len(bars) - 1, 59, -1):
        if bars[k]['h'] >= max(b['h'] for b in bars[k - 59:k]):
            a['new60'] = bars[k]['d']
            break
    # 周涨跌：最新收盘相对上周最后一个交易日收盘
    monday = last['d'] - timedelta(days=last['d'].weekday())
    base = [b for b in bars if b['d'] < monday]
    this_week = [b for b in bars if b['d'] >= monday]
    a['week'] = (last['c'] / base[-1]['c'] - 1, base[-1]['d'], max(b['h'] for b in this_week),
                 min(b['l'] for b in this_week)) if base else None
    return a


def print_market(p, symbols, market, held, sym_of, us_session, errors):
    p('')
    p('—— 行情（Yahoo 1 年日线；收盘价均为正式收盘）——')
    for sym in symbols:
        a = market.get(sym)
        if not a:
            continue
        if 'error' in a:
            p('%s：%s' % (sym, a['error']))
            continue
        tick = next((t for t, y in sym_of.items() if y == sym and t in held), None)
        live, live_src, live_ts = a['live'], a['live_src'], a['live_ts']
        check = ''
        if tick:
            ins = held[tick].get('instrument') or {}
            t212_price = convert(held[tick].get('currentPrice'), ins.get('currency'), a['cur'])
            yahoo_ref = live if live is not None else a['last']['c']
            if t212_price is not None and yahoo_ref:
                diff = t212_price / yahoo_ref - 1
                note = ''
                if us_session.startswith('夜盘') and tick.endswith('_US_EQ'):
                    note = '；Yahoo 没有夜盘数据，差异来自夜盘交易'
                elif abs(diff) > 0.01:
                    note = '；差异超过 1%，请用搜索核实'
                check = '｜T212 现价与 Yahoo %s相差 %s%s' % ('实时价' if live is not None else '收盘价', pct(diff), note)
            if t212_price is not None:
                live, live_src, live_ts = t212_price, 'T212 现价', None
        lb = a['last']
        line1 = '%s（%s）收盘 %s（%s；开 %s 高 %s 低 %s）日 %s' % (
            sym, a['cur'], price(lb['c']), day(lb['d']), price(lb['o']), price(lb['h']), price(lb['l']), pct(a['chg']))
        if live is not None:
            line1 += '｜实时 %s（%s%s，较收盘 %s）' % (
                price(live), live_src,
                (' ' + datetime.fromtimestamp(live_ts, timezone.utc).astimezone(LON).strftime('%m-%d %H:%M')) if live_ts else '',
                pct(live / a['last']['c'] - 1))
        p(line1 + check)
        rsi_text = 'RSI 收盘 %s' % ('%.1f' % a['rsi'] if a['rsi'] is not None else '数据不足')
        if live is not None and a['rsi'] is not None:
            rsi_text += ' / 实时 %.1f' % rsi(a['closes'] + [live])
        parts = [rsi_text]
        for n in (20, 50, 200):
            s = a['sma%d' % n]
            parts.append('SMA%d %s' % (n, ('%s（%s）' % (price(s), pct(a['last']['c'] / s - 1))) if s else '数据不足'))
        if a['sma20']:
            parts[1] += '，连续 %d 天收在%s' % (a['streak'], '上方' if a['above'] else '下方')
        p('  ' + '｜'.join(parts))
        hl = []
        for n in (5, 20, 60):
            w = a['w%d' % n]
            if w:
                hl.append('%d 日 %s / %s' % (n, price(w[0]), price(w[2])))
        w52 = a['w52']
        hl.append('52 周 %s（%s）/ %s（%s）' % (price(w52[0]), w52[1].strftime('%m-%d'), price(w52[2]), w52[3].strftime('%m-%d')))
        dd = []
        if a['w60']:
            dd.append('距 60 日最高价 %s（%s）%s' % (price(a['w60'][0]), a['w60'][1].strftime('%m-%d'), pct(a['last']['c'] / a['w60'][0] - 1)))
        dd.append('距 52 周最高价 %s' % pct(a['last']['c'] / w52[0] - 1))
        if a['week']:
            dd.append('周 %s（自 %s 收盘；本周高 %s 低 %s）' % (
                pct(a['week'][0]), a['week'][1].strftime('%m-%d'), price(a['week'][2]), price(a['week'][3])))
        p('  高/低：' + '｜'.join(hl))
        p('  ' + '｜'.join(dd) + ('｜共 %d 根日线' % a['n'] if a['n'] < 200 else ''))
    if errors:
        p('行情获取失败：' + '；'.join(errors))


# ---------- 主流程 ----------

def parse_args(argv):
    since, watch, only_market = 'latest:日报', [], False
    i = 0
    while i < len(argv):
        if argv[i] == '--only-market':
            only_market = True
            i += 1
        elif argv[i] == '--since' and i + 1 < len(argv):
            since = argv[i + 1]
            i += 2
        elif argv[i] == '--watch' and i + 1 < len(argv):
            watch += [w.strip() for w in argv[i + 1].split(',') if w.strip()]
            i += 2
        else:
            sys.stderr.write('无法识别的参数：%s\n\n%s' % (argv[i], __doc__))
            sys.exit(2)
    return since, watch, only_market


def resolve_since(spec, now):
    if spec.startswith('latest:'):
        kind = spec[len('latest:'):]
        try:
            import reports
            found = [r for r in reports.scan() if reports.kind_ok(r, kind)]
        except Exception as e:  # noqa: BLE001
            return now - timedelta(hours=24), '找不到报告（%s），改用最近 24 小时' % e
        if not found:
            return now - timedelta(hours=24), '没有找到“%s”报告，改用最近 24 小时' % kind
        r = found[-1]
        hhmm = r['time'] or '0000'
        try:
            t = datetime.strptime(r['date'] + hhmm, '%Y-%m-%d%H%M').replace(tzinfo=LON)
        except ValueError:
            return now - timedelta(hours=24), '报告日期无法识别，改用最近 24 小时'
        return t - SINCE_OVERLAP, '上一份报告 %s 的时间往前多取 30 分钟；上一份报告已经写过的成交不要重复算作新操作' % r['path']
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(spec, fmt).replace(tzinfo=LON), '按参数指定'
        except ValueError:
            pass
    sys.stderr.write('--since 格式不对：%s\n' % spec)
    sys.exit(2)


def session_labels(now):
    ny = now.astimezone(NY)
    wd, hm = ny.weekday(), ny.hour * 60 + ny.minute
    if wd == 5 or (wd == 4 and hm >= 20 * 60) or (wd == 6 and hm < 21 * 60):
        us = '周末休市'
    elif 20 * 60 <= hm < 21 * 60:
        us = '每日暂停（美东 20:00–21:00）'
    elif hm >= 21 * 60 or hm < 4 * 60:
        us = '夜盘（美东 21:00–04:00）'
    elif hm < 9 * 60 + 30:
        us = '盘前'
    elif hm < 16 * 60:
        us = '正盘'
    else:
        us = '盘后'
    ln = now.astimezone(LON)
    lse = '开盘中' if ln.weekday() < 5 and 8 * 60 <= ln.hour * 60 + ln.minute < 16 * 60 + 30 else '未开盘或已收盘'
    return ny, us, lse


def main():
    since_spec, watch, only_market = parse_args(sys.argv[1:])
    started = time.time()
    now = datetime.now(timezone.utc)
    since, since_note = resolve_since(since_spec, now)
    api = T212()
    pool = ThreadPoolExecutor(max_workers=6)
    out = []
    p = out.append

    if only_market:
        if not watch:
            sys.stderr.write('--only-market 需要配合 --watch 使用\n')
            sys.exit(2)
        summary, positions, orders = {}, [], []
    else:
        try:
            summary = api.get('/equity/account/summary')
            positions = api.get('/equity/positions')
            orders = api.get('/equity/orders')
        except Exception as e:  # noqa: BLE001
            print('Trading 212 数据获取失败：%s' % e)
            print('按规则：本次不给出任何买卖建议，只汇报失败原因。')
            sys.exit(1)

    # 需要行情的代码
    held = {}
    for pos in positions:
        ins = pos.get('instrument') or {}
        held[ins.get('ticker')] = pos
    symbols, sym_of = [], {}
    for t in list(held) + [o.get('ticker') for o in orders]:
        y = yahoo_symbol(t or '')
        sym_of[t] = y
        if y and y not in symbols:
            symbols.append(y)
    extras = [] if only_market else ['^NDX', 'GBPUSD=X'] + (['BTC-USD'] if any(base_name(t) == 'IB1T' for t in held) else [])
    for s in watch + extras:
        if s not in symbols:
            symbols.append(s)
    futures = [pool.submit(fetch_symbol, s, not any(c in s for c in '.^=-')) for s in symbols]

    history_err = tx_err = None
    history, transactions = [], []
    try:
        if only_market:
            raise RuntimeError('只取行情')
        page = api.get('/equity/history/orders?limit=50', history=True)
        history += page.get('items') or []
        pages = 1
        while page.get('nextPagePath') and pages < MAX_HISTORY_PAGES:
            fills = [parse_ts((it.get('fill') or {}).get('filledAt')) for it in history]
            fills = [f for f in fills if f]
            if fills and min(fills) < min(since, RESERVE_FLOOR - timedelta(days=1)):
                break
            page = api.get(page['nextPagePath'], history=True)
            history += page.get('items') or []
            pages += 1
    except Exception as e:  # noqa: BLE001
        history_err = str(e)
    try:
        if only_market:
            raise RuntimeError('只取行情')
        page = api.get('/history/transactions?limit=50', history=True)
        transactions += page.get('items') or []
        pages = 1
        while page.get('nextPagePath') and pages < MAX_HISTORY_PAGES:
            stamps = [parse_ts(x.get('dateTime')) for x in transactions]
            stamps = [x for x in stamps if x]
            if stamps and min(stamps) < since:
                break
            page = api.get(page['nextPagePath'], history=True)
            transactions += page.get('items') or []
            pages += 1
    except Exception as e:  # noqa: BLE001
        tx_err = str(e)

    now_ts = time.time()
    market, errors = {}, []
    for f in futures:
        sym, daily, err, ext = f.result()
        if daily is None:
            errors.append('%s（%s）' % (sym, err))
            continue
        try:
            market[sym] = analyse(sym, daily, ext, now_ts)
        except Exception as e:  # noqa: BLE001
            errors.append('%s（计算出错：%s）' % (sym, e))
    pool.shutdown()
    fx = market.get('GBPUSD=X')
    gbpusd = (fx['live'] or fx['last']['c']) if fx and 'error' not in fx else None

    # ---------- 输出 ----------
    ny, us_session, lse_session = session_labels(now)
    p('===== %s（只读）=====' % ('行情补查' if only_market else 'Trading 212 与行情快照'))
    p('运行时间：伦敦 %s（周%s）｜美东 %s｜美股：%s｜伦交所：%s（未考虑节假日）' % (
        lon(now, '%Y-%m-%d %H:%M'), WEEKDAY[now.astimezone(LON).weekday()], ny.strftime('%m-%d %H:%M'),
        us_session, lse_session))
    if only_market:
        print_market(p, symbols, market, held, sym_of, us_session, errors)
        print('\n'.join(out))
        return

    cash = summary.get('cash') or {}
    inv = summary.get('investments') or {}
    total = summary.get('totalValue')
    avail, reserved, in_pies = cash.get('availableToTrade') or 0, cash.get('reservedForOrders') or 0, cash.get('inPies') or 0
    pos_value = sum(((x.get('walletImpact') or {}).get('currentValue') or 0) for x in positions)
    main_acct = pos_value + avail + reserved + in_pies
    pot = total - main_acct if total is not None else None
    p('')
    p('—— 账户（英镑）——')
    p('总资产 %s｜可用现金 %s｜挂单占用 %s｜饼图现金 %s｜持仓市值 %s（账户接口 %s）' % (
        money(total), money(avail), money(reserved), money(in_pies), money(pos_value), money(inv.get('currentValue'))))
    p('主账户 = 持仓 + 可用现金 + 挂单占用 + 饼图现金 = %s｜消费 pot = 总资产 − 主账户 = %s' % (money(main_acct), money(pot)))
    p('投资成本 %s｜未实现盈亏 %s｜已实现盈亏（账户累计）%s' % (
        money(inv.get('totalCost')), smoney(inv.get('unrealizedProfitLoss')), smoney(inv.get('realizedProfitLoss'))))

    p('')
    p('—— 持仓（价格为交易货币；市值、成本、盈亏为英镑，含汇率影响）——')
    p('标的 | 数量（其中饼图内）| 均价 | 现价 | 市值 | 成本 | 浮盈亏（%） | 汇率影响 | 占总资产 / 主账户')
    for t, pos in held.items():
        ins, w = pos.get('instrument') or {}, pos.get('walletImpact') or {}
        value, cost = w.get('currentValue'), w.get('totalCost')
        pl = w.get('unrealizedProfitLoss')
        p('%s | %s（%s）| %s %s | %s | %s | %s | %s（%s） | %s | %s / %s' % (
            sym_of.get(t) or t, '{:g}'.format(pos.get('quantity') or 0), '{:g}'.format(pos.get('quantityInPies') or 0),
            price(pos.get('averagePricePaid')), ins.get('currency', ''), price(pos.get('currentPrice')),
            money(value), money(cost), smoney(pl), pct(pl / cost if pl is not None and cost else None),
            smoney(w.get('fxImpact')) if w.get('fxImpact') is not None else '—',
            pct(value / total if value and total else None, False), pct(value / main_acct if value and main_acct else None, False)))
    p('可用现金占总资产 %s / 主账户 %s' % (pct(avail / total if total else None, False), pct(avail / main_acct if main_acct else None, False)))

    def live_price_of(t):
        y = sym_of.get(t)
        m = market.get(y) if y else None
        if t in held:
            ins = held[t].get('instrument') or {}
            return held[t].get('currentPrice'), ins.get('currency', ''), 'T212'
        if m and 'error' not in m:
            return (m['live'] or m['last']['c']), m['cur'], ('Yahoo 实时' if m['live'] else 'Yahoo 收盘')
        return None, '', ''

    def order_gbp(o):
        q, lp, cur = abs(o.get('quantity') or 0), o.get('limitPrice') or o.get('stopPrice'), (o.get('instrument') or {}).get('currency')
        if o.get('value'):
            return o['value']
        if lp is None:
            return None
        if cur == 'USD':
            return q * lp / gbpusd if gbpusd else None
        if cur in ('GBX', 'GBp'):
            return q * lp / 100
        if cur == 'GBP':
            return q * lp
        return None

    p('')
    p('—— 挂单 ——')
    if not orders:
        p('无')
    pending_buys = {}
    for o in orders:
        t = o.get('ticker', '')
        ins = o.get('instrument') or {}
        side = '买' if (o.get('side') or '').upper() == 'BUY' else '卖'
        gbp = order_gbp(o)
        if side == '买':
            pending_buys[t] = pending_buys.get(t, 0) + (gbp or 0)
        lp = o.get('limitPrice') or o.get('stopPrice')
        cur_price, cur_unit, src = live_price_of(t)
        dist = ''
        if cur_price is not None and lp:
            cmp_price = convert(cur_price, cur_unit, ins.get('currency'))
            dist = '｜最新价 %s（%s，距挂单价 %s）' % (price(cmp_price), src, pct(cmp_price / lp - 1))
        p('%s %s %s 股 %s价 %s %s ≈ £%s｜%s｜延长时段：%s｜%s 创建｜来源 %s%s' % (
            sym_of.get(t) or t, side, '{:g}'.format(abs(o.get('quantity') or 0)),
            '限' if (o.get('type') or '').upper() == 'LIMIT' else (o.get('type') or ''), price(lp), ins.get('currency', ''),
            money(gbp), o.get('timeInForce') or '', '是' if o.get('extendedHours') else '否',
            lon(parse_ts(o.get('createdAt'))), o.get('initiatedFrom') or '', dist))

    p('')
    p('—— %s 以来的成交与撤单（伦敦时间；%s）——' % (lon(since, '%Y-%m-%d %H:%M'), since_note))
    if history_err:
        p('历史订单获取失败：%s' % history_err)
    else:
        shown = 0
        for it in history:
            o, f = it.get('order') or {}, it.get('fill') or {}
            filled = parse_ts(f.get('filledAt'))
            if filled and filled < since:
                break
            t = o.get('ticker', '')
            side = '买入' if (o.get('side') or '').upper() == 'BUY' else '卖出'
            if filled:
                w = f.get('walletImpact') or {}
                taxes = sum(abs(x.get('quantity') or 0) for x in (w.get('taxes') or []))
                p('%s %s %s %s 股 @ %s %s｜英镑 %s｜已实现 %s%s｜%s %s｜来源 %s' % (
                    lon(filled), side, sym_of.get(t) or t, '{:g}'.format(abs(f.get('quantity') or 0)), price(f.get('price')),
                    (o.get('instrument') or {}).get('currency', ''), money(w.get('netValue')),
                    smoney(w.get('realisedProfitLoss')) if w.get('realisedProfitLoss') is not None else '—',
                    ('｜税费 %s' % money(taxes)) if taxes else '', o.get('type') or '', f.get('tradingMethod') or '',
                    o.get('initiatedFrom') or ''))
            else:
                p('%s：%s %s %s 股 %s %s（%s 创建；API 不提供撤单时间，按列表顺序在这段时间内）' % (
                    o.get('status') or '未成交', side, sym_of.get(t) or t, '{:g}'.format(abs(o.get('quantity') or 0)),
                    price(o.get('limitPrice')), (o.get('instrument') or {}).get('currency', ''), lon(parse_ts(o.get('createdAt')))))
            shown += 1
        if not shown:
            p('无')

    p('')
    p('—— 同一时段的资金流水 ——')
    spend = 0.0
    if tx_err:
        p('资金流水获取失败：%s' % tx_err)
    else:
        interest_n, interest_sum, shown = 0, 0.0, 0
        for x in transactions:
            ts = parse_ts(x.get('dateTime'))
            if ts and ts < since:
                continue
            amt = x.get('amount') or 0
            kind = x.get('type') or ''
            if kind == 'INTEREST_ON_FREE_CASH':
                interest_n += 1
                interest_sum += amt
                continue
            note = ''
            if kind == 'WITHDRAW':
                spend += amt
                note = '（卡消费或转出）'
            elif kind == 'DEPOSIT' and 0 < amt < CASHBACK_MAX:
                note = '（小额入账，通常是卡消费返现）'
            elif kind == 'DEPOSIT':
                note = '（入金）'
            p('%s %s %s %s%s' % (lon(ts), kind, smoney(amt), x.get('currency') or '', note))
            shown += 1
        if interest_n:
            p('现金利息 %d 笔，合计 %s' % (interest_n, smoney(interest_sum)))
        elif not shown:
            p('无')
        p('本时段 WITHDRAW 合计 %s（卡消费从消费 pot 扣款；流水通常在刷卡后的次日凌晨才出现，pot 余额会先变）' % smoney(spend))

    print_market(p, symbols, market, held, sym_of, us_session, errors)

    # ---------- 风控 ----------
    p('')
    p('—— 风控数据 ——')
    tech_parts, other_us, tech_total = [], [], 0.0
    for t in set(held) | set(pending_buys):
        b = base_name(t)
        v = ((held.get(t) or {}).get('walletImpact') or {}).get('currentValue') or 0
        pb = pending_buys.get(t, 0)
        if b == 'XNAQ' or (t.endswith('_US_EQ') and b in US_TECH):
            tech_total += v + pb
            bits = ([money(v)] if v else []) + (['买单 %s' % money(pb)] if pb else [])
            tech_parts.append('%s %s' % (b, ' + '.join(bits)))
        elif t.endswith('_US_EQ'):
            other_us.append('%s %s' % (b, money(v + pb)))
    p('美股科技集中度 = %s ÷ 主账户 %s = %s（上限 60%%）：%s' % (
        money(tech_total), money(main_acct), pct(tech_total / main_acct if main_acct else None, False),
        '、'.join(sorted(tech_parts)) or '无'))
    p('  名单外的美股持仓或买单：%s' % ('、'.join(other_us) if other_us else '无'))
    crypto = [(t, ((pos.get('walletImpact') or {}).get('currentValue') or 0)) for t, pos in held.items()
              if base_name(t) == 'IB1T' or any(k in ((pos.get('instrument') or {}).get('name') or '') for k in ('Bitcoin', 'Ethereum', 'Crypto'))]
    cv = sum(v for _, v in crypto)
    p('加密资产：%s，合计 %s，占总资产 %s / 主账户 %s（上限 15%%）' % (
        '、'.join(base_name(t) for t, _ in crypto) or '无', money(cv),
        pct(cv / total if total else None, False), pct(cv / main_acct if main_acct else None, False)))

    xnaq = market.get('XNAQ.L')
    new60 = xnaq.get('new60') if xnaq and 'error' not in xnaq else None
    if new60 is None:
        p('纳指备用金：XNAQ.L 行情获取失败，无法确定本轮起点')
    else:
        start = max(RESERVE_FLOOR, datetime(new60.year, new60.month, new60.day, tzinfo=LON))
        p('纳指备用金：本轮起点 %s（XNAQ 最近一次创 60 日新高在 %s，与 2026-12-01 取较晚者）' % (
            start.strftime('%Y-%m-%d'), new60.strftime('%Y-%m-%d')))
        if history_err:
            p('  历史订单获取失败，无法计算本轮已动用金额')
        else:
            used, cashback = [], []
            for it in history:
                o, f = it.get('order') or {}, it.get('fill') or {}
                filled = parse_ts(f.get('filledAt'))
                if not filled or base_name(o.get('ticker', '')) != 'XNAQ' or (o.get('side') or '').upper() != 'BUY':
                    continue
                if filled < start:
                    continue
                amount = abs((f.get('walletImpact') or {}).get('netValue') or 0)
                (cashback if amount < CASHBACK_MAX else used).append((filled, amount, o.get('initiatedFrom') or ''))
            used_sum = sum(x[1] for x in used)
            remaining = max(RESERVE - used_sum, 0)
            p('  本轮 XNAQ 买入（每笔不少于 £5，计入已动用）：%s｜合计 %s｜剩余备用金 = 200.00 − %s = %s' % (
                '、'.join('%s £%s（%s）' % (lon(d, '%m-%d'), money(v), s) for d, v, s in used) or '无',
                money(used_sum), money(used_sum), money(remaining)))
            p('  本轮返现小额买入（低于 £5，不计入）：%s' % (
                '、'.join('%s £%s' % (lon(d, '%m-%d'), money(v)) for d, v, _ in cashback) or '无'))
            p('现金底线：可用现金 %s − 剩余备用金 %s = %s（%s）' % (
                money(avail), money(remaining), smoney(avail - remaining), '未触碰' if avail >= remaining else '已跌破'))
    p('GBP/USD %s' % (price(gbpusd) if gbpusd else '获取失败'))
    p('（快照用时 %.0f 秒）' % (time.time() - started))
    print('\n'.join(out))


if __name__ == '__main__':
    main()
