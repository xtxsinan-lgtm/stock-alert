# -*- coding: utf-8 -*-
"""
A股个股择时提示工具
==================
信号(均在收盘后计算,建议次日开盘参考执行):
  1. 量增价滞(用户信号): 5日均量 > 1.8x 60日均量 且 5日涨幅 < 2%  -> 顶部预警
  2. 趋势破位: 收盘 < 60日均线                                   -> 离场预警
  3. RSI过热回落: RSI14 曾>75 后跌破70                            -> 过热预警
  4. 大盘风控: 沪深300 收盘 < 200日均线                           -> 系统性风险预警

用法:
  python timing_tool.py 600519          # 查询个股当前信号
  python timing_tool.py 600519 000858   # 多只
  python timing_tool.py --verify a.csv  # 用本地CSV(date,open,close,vol)复现S1策略交易,交叉验证

数据源: 东方财富公开行情API(免费,无需token)。价格用后复权。
注意: 本工具只做"预警提示",不构成买卖建议。回测显示这些信号
      能降低回撤,但并不能稳定提高收益,详见分析报告。
"""
import sys, json, urllib.request

K_VOL, P_RET = 1.8, 0.02          # 量增价滞参数
RSI_HOT, RSI_COOL = 75, 70        # RSI过热参数

def ma(a, n):
    out = [None]*len(a); s = 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n: s -= a[i-n]
        if i >= n-1: out[i] = s/n
    return out

def rsi(c, n=14):
    out = [None]*len(c); ag = al = 0.0
    for i in range(1, len(c)):
        ch = c[i]-c[i-1]; g = max(ch,0); l = max(-ch,0)
        if i <= n:
            ag += g/n; al += l/n
            if i == n: out[i] = 100.0 if al==0 else 100-100/(1+ag/al)
        else:
            ag = (ag*(n-1)+g)/n; al = (al*(n-1)+l)/n
            out[i] = 100.0 if al==0 else 100-100/(1+ag/al)
    return out

def s1_signal(close, vol, K=K_VOL, P=P_RET):
    """量增价滞: 返回bool列表"""
    v5, v60 = ma(vol,5), ma(vol,60)
    sig = [False]*len(close)
    for i in range(60, len(close)):
        if v5[i] > K*v60[i] and close[i]/close[i-5]-1 < P:
            sig[i] = True
    return sig

# ---------------- 数据获取 ----------------
def secid(code):
    if code == '000300':          # 沪深300指数在沪市
        return '1.000300'
    return ('1.' if code.startswith(('5','6','9')) else '0.') + code

def fetch(code, fqt=2, beg='20150101'):
    url = ('https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%s'
           '&fields1=f1,f3&fields2=f51,f52,f53,f56&klt=101&fqt=%d&beg=%s&end=20500101'
           % (secid(code), fqt, beg))
    with urllib.request.urlopen(url, timeout=20) as r:
        j = json.load(r)
    name = j['data'].get('name') or code
    rows = [k.split(',') for k in j['data']['klines']]
    return name, [(r[0], float(r[1]), float(r[2]), float(r[3])) for r in rows]

# ---------------- 信号分析 ----------------
def analyze(code):
    name, rows = fetch(code)
    dates = [r[0] for r in rows]; close = [r[2] for r in rows]; vol = [r[3] for r in rows]
    ma20, ma60 = ma(close,20), ma(close,60)
    r = rsi(close); s1 = s1_signal(close, vol)
    # 大盘风控
    _, idx = fetch('000300', fqt=0)
    iclose = [x[2] for x in idx]; ima200 = ma(iclose,200)
    mkt_ok = iclose[-1] > ima200[-1] if ima200[-1] else True
    i = len(rows)-1
    hot = False; overheat_now = False
    for j_ in range(max(0,i-120), i+1):
        if r[j_] is None: continue
        if r[j_] > RSI_HOT: hot = True
        elif r[j_] < RSI_COOL and hot:
            overheat_now = (j_ == i); hot = False
    print('='*46)
    print('%s (%s)  %s  收盘 %.2f(后复权)' % (name, code, dates[i], close[i]))
    print('-'*46)
    warn = []
    if s1[i]: warn.append('量增价滞: 近5日放量%.1f倍但涨幅仅%.1f%% -> 顶部预警' %
                          (ma(vol,5)[i]/ma(vol,60)[i], (close[i]/close[i-5]-1)*100))
    if ma60[i] and close[i] < ma60[i]: warn.append('趋势破位: 收盘低于60日均线 -> 离场预警')
    if overheat_now: warn.append('RSI过热回落: RSI14自75上方跌破70 -> 过热预警')
    if not mkt_ok: warn.append('大盘风控: 沪深300低于200日均线 -> 系统性风险预警')
    if warn:
        for w in warn: print('[预警] ' + w)
    else:
        trend = '多头(价>MA20>MA60)' if (ma20[i] and close[i]>ma20[i]>ma60[i]) else '中性'
        print('[正常] 无预警信号, 趋势状态: %s' % trend)
    # 最近90日内的历史信号
    recent = [(dates[j_],) for j_ in range(max(60,i-90), i) if s1[j_]]
    if recent:
        print('近90日量增价滞信号: %s' % ', '.join(d for d, in recent))
    print('提示: 回测显示单一信号胜率有限, 仅供参考, 不构成投资建议。')

# ---------------- 交叉验证/回测 ----------------
def backtest_s1(rows):
    """S1策略: 默认持有, 量增价滞卖出, 收盘>MA20买回; T+1开盘执行"""
    n = len(rows); close = [r[2] for r in rows]; vol = [r[3] for r in rows]
    m20 = ma(close,20); s1 = s1_signal(close, vol)
    log = []; pos = 0; pending = None
    for i in range(n):
        if pending=='B' and pos==0: pos=1; log.append(('B', rows[i][0]))
        elif pending=='S' and pos==1: pos=0; log.append(('S', rows[i][0]))
        pending = None
        if i < 201 or i == n-1: continue
        if pos==1 and s1[i]: pending='S'
        elif pos==0 and m20[i] and close[i]>m20[i]: pending='B'
    return log

if __name__ == '__main__':
    args = sys.argv[1:]
    if not args:
        print(__doc__); sys.exit(0)
    if args[0] == '--verify':
        rows = []
        for line in open(args[1], encoding='utf-8'):
            p = line.strip().split(',')
            if len(p) >= 4: rows.append((p[0], float(p[1]), float(p[2]), float(p[3])))
        for side, d in backtest_s1(rows): print(side + d)
    else:
        for c in args: analyze(c)
