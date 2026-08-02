# -*- coding: utf-8 -*-
"""
放量滞跌买入 / 量增价滞卖出 —— 双向择时策略回测
====================================================
买入信号(放量滞跌): 短期均量 > 长期均量 * K倍  且  N日涨跌幅 > 底部阈值(如 -2%)   —— 缩量下跌变放量抗跌,疑似止跌
卖出信号(量增价滞): 短期均量 > 长期均量 * K倍  且  N日涨跌幅 < 顶部阈值(如 +2%)   —— 放量却涨不动,疑似出货

信号收盘计算,次日开盘执行(T+1),单边成本0.1%。
用法:
  python roundtrip_backtest.py            # 用默认参数跑15只股票 5y/3y/1y 对比
  python roundtrip_backtest.py --scan      # 对底部阈值做敏感性扫描
"""
import json, sys, time, subprocess, datetime

STOCKS = [
    ('600519', '贵州茅台'), ('000858', '五粮液'), ('600036', '招商银行'),
    ('601318', '中国平安'), ('600030', '中信证券'), ('600900', '长江电力'),
    ('601088', '中国神华'), ('601899', '紫金矿业'), ('600276', '恒瑞医药'),
    ('000333', '美的集团'), ('000651', '格力电器'), ('002415', '海康威视'),
    ('600887', '伊利股份'), ('000002', '万科A'), ('600104', '上汽集团'),
]

COST = 0.001  # 单边成本

def ma(a, n):
    out = [None]*len(a); s = 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n: s -= a[i-n]
        if i >= n-1: out[i] = s/n
    return out

def tcsym(code):
    return ('sh' if code.startswith(('5', '6', '9')) else 'sz') + code

def _tc_page(sym, end_date, count=640, retries=4):
    end_part = end_date or ''
    url = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,%s,%d,hfq'
           % (sym, end_part, count))
    last_err = None
    for attempt in range(retries):
        try:
            out = subprocess.run(['curl', '-s', '--max-time', '20', url], capture_output=True, check=True)
            j = json.loads(out.stdout)
            d = j['data'][sym]
            key = 'hfqday' if 'hfqday' in d else 'day'
            return d[key]
        except Exception as e:
            last_err = e
            time.sleep(1.0*(attempt+1))
    raise last_err

def fetch(code, pages=5):
    """腾讯行情接口分页拉取(每页最多640个交易日,前复权),往回翻pages页覆盖约10-13年"""
    sym = tcsym(code)
    all_rows = {}
    end_date = None
    for _ in range(pages):
        rows = _tc_page(sym, end_date)
        if not rows: break
        for r in rows:
            # r: [date, open, close, high, low, volume, ...]
            all_rows[r[0]] = (r[0], float(r[1]), float(r[2]), float(r[5]))
        oldest = rows[0][0]
        if end_date == oldest: break
        y, m, d = [int(x) for x in oldest.split('-')]
        prev = (datetime.date(y, m, d) - datetime.timedelta(days=1)).isoformat()
        end_date = prev
        if len(rows) < 640: break
    dates_sorted = sorted(all_rows.keys())
    rows_out = [all_rows[d] for d in dates_sorted]
    return code, rows_out

_CACHE = {}
def fetch_cached(code):
    if code not in _CACHE:
        _CACHE[code] = fetch(code)
    return _CACHE[code]

def gen_signals(close, vol, short=5, long=60, K=1.8, N=5, top=0.02, bottom=-0.02):
    vs, vl = ma(vol, short), ma(vol, long)
    n = len(close)
    buy = [False]*n; sell = [False]*n
    for i in range(max(long, N), n):
        if vs[i] is None or vl[i] is None or vl[i] == 0: continue
        ratio = vs[i] / vl[i]
        retN = close[i]/close[i-N] - 1
        if ratio > K:
            if retN < top: sell[i] = True
            if retN > bottom: buy[i] = True
    return buy, sell

def roundtrip_return(dates, close, buy, sell, start_i, end_i):
    """独立在 [start_i, end_i] 窗口内跑策略: 起始空仓,信号收盘算/次日开盘执行(此处用收盘价近似执行价)。
    返回 (总收益率, 交易记录[(side,date,price)])"""
    pos = 0; cash = 1.0; shares = 0.0; pending = None
    trades = []
    for i in range(start_i, end_i+1):
        if pending == 'B' and pos == 0:
            shares = cash*(1-COST)/close[i]; cash = 0.0; pos = 1
            trades.append(('B', dates[i], close[i]))
        elif pending == 'S' and pos == 1:
            cash = shares*close[i]*(1-COST); shares = 0.0; pos = 0
            trades.append(('S', dates[i], close[i]))
        pending = None
        if i == end_i: continue
        if pos == 0 and buy[i]: pending = 'B'
        elif pos == 1 and sell[i]: pending = 'S'
    final_val = cash + shares*close[end_i]
    return final_val - 1.0, trades

def buyhold_return(close, start_i, end_i):
    return close[end_i]/close[start_i] - 1.0

def find_index_on_or_after(dates, target):
    for i, d in enumerate(dates):
        if d >= target: return i
    return len(dates)-1

def window_start_date(end_date, years):
    y, m, d = [int(x) for x in end_date.split('-')]
    try:
        return '%04d-%02d-%02d' % (y-years, m, d)
    except ValueError:
        return '%04d-%02d-%02d' % (y-years, m, d-1)

NAME_MAP = dict(STOCKS)

def run_main(params, verbose=True):
    results = {1: [], 3: [], 5: []}
    per_stock_detail = []
    for code, _ in STOCKS:
        _, rows = fetch_cached(code)
        name = NAME_MAP[code]
        dates = [r[0] for r in rows]; close = [r[2] for r in rows]; vol = [r[3] for r in rows]
        buy, sell = gen_signals(close, vol, **params)
        end_i = len(dates)-1
        end_date = dates[end_i]
        detail = {'code': code, 'name': name}
        for yrs in (1, 3, 5):
            sd = window_start_date(end_date, yrs)
            start_i = find_index_on_or_after(dates, sd)
            rt, trades = roundtrip_return(dates, close, buy, sell, start_i, end_i)
            bh = buyhold_return(close, start_i, end_i)
            results[yrs].append((rt, bh))
            detail[yrs] = {'rt': rt, 'bh': bh, 'trades': trades}
        per_stock_detail.append(detail)
        if verbose:
            print('%-10s %-8s ' % (code, name), end='')
            for yrs in (1, 3, 5):
                d = detail[yrs]
                print('  %dy: RT=%+7.1f%% BH=%+7.1f%% (n=%d)' % (yrs, d['rt']*100, d['bh']*100, len(d['trades'])), end='')
            print()
    if verbose:
        print('-'*100)
        for yrs in (1, 3, 5):
            rts = [x[0] for x in results[yrs]]; bhs = [x[1] for x in results[yrs]]
            avg_rt = sum(rts)/len(rts); avg_bh = sum(bhs)/len(bhs)
            # 等权组合收益(简单平均近似,不做再平衡)
            print('%dy 等权15股平均: 策略=%+.1f%%   持有=%+.1f%%   差值=%+.1f%%' %
                  (yrs, avg_rt*100, avg_bh*100, (avg_rt-avg_bh)*100))
    return results, per_stock_detail

if __name__ == '__main__':
    default_params = dict(short=5, long=60, K=1.8, N=5, top=0.02, bottom=-0.02)
    if '--scan' in sys.argv:
        for bottom in (-0.01, -0.015, -0.02, -0.03, -0.04):
            p = dict(default_params); p['bottom'] = bottom
            print('\n=== bottom threshold = %.1f%% ===' % (bottom*100))
            results, detail = run_main(p, verbose=False)
            for yrs in (1, 3, 5):
                rts = [x[0] for x in results[yrs]]; bhs = [x[1] for x in results[yrs]]
                ntr_total = sum(len(d[yrs]['trades']) for d in detail)
                avg_rt = sum(rts)/len(rts); avg_bh = sum(bhs)/len(bhs)
                print('  %dy 策略=%+.1f%% 持有=%+.1f%% 差=%+.1f%%  (共%d笔交易/15股)' % (yrs, avg_rt*100, avg_bh*100, (avg_rt-avg_bh)*100, ntr_total))
    else:
        run_main(default_params)
