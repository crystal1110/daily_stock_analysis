# -*- coding: utf-8 -*-
"""
虚拟炒股平台（模拟盘）
两个虚拟账户，各 1 万元：稳健 steady / 激进 aggressive
每个交易日收盘后运行：先卖后买，按收盘价成交，计手续费、印花税，100股一手，T+1，涨跌停限制。
数据源：baostock（免费）。仅为模拟，不涉及真实资金。
"""
import os, json, csv, math, datetime as dt, smtplib, sys
from email.mime.text import MIMEText
from email.header import Header

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
TRADES = os.path.join(HERE, "trades.csv")
INIT_CASH = 10000.0
EXCLUDE_PREFIX = ("sh.688", "sh.689")  # 科创板需50万资产，不买

# ---------------- 费用 ----------------
def fee(amount, side):
    f = max(5.0, amount * 0.00025) + amount * 0.00001
    if side == "sell":
        f += amount * 0.0005
    return round(f, 2)

# ---------------- 数据 ----------------
class Data:
    def __init__(self):
        import baostock as bs
        self.bs = bs
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError("baostock login failed: " + lg.error_msg)

    def _rows(self, rs):
        out = []
        while rs.error_code == "0" and rs.next():
            out.append(rs.get_row_data())
        return out

    def last_trade_date(self, today):
        start = (today - dt.timedelta(days=15)).isoformat()
        rows = self._rows(self.bs.query_trade_dates(start_date=start, end_date=today.isoformat()))
        days = [r[0] for r in rows if r[1] == "1"]
        return days[-1] if days else None

    def universe(self, which):
        rs = self.bs.query_hs300_stocks() if which == "hs300" else self.bs.query_zz500_stocks()
        return [(r[1], r[2]) for r in self._rows(rs)]  # (code, name)

    def hist(self, code, end, days=130):
        start = (dt.date.fromisoformat(end) - dt.timedelta(days=days)).isoformat()
        rs = self.bs.query_history_k_data_plus(
            code, "date,close,volume,pctChg,tradestatus,isST",
            start_date=start, end_date=end, frequency="d", adjustflag="3")
        out = []
        for r in self._rows(rs):
            try:
                if r[4] != "1" or not r[1]:
                    continue
                out.append({"date": r[0], "close": float(r[1]), "volume": float(r[2] or 0),
                            "pct": float(r[3] or 0), "st": r[5] == "1"})
            except ValueError:
                continue
        return out

    def close(self):
        self.bs.logout()

# ---------------- 指标 ----------------
def ma(xs, n, back=0):
    seg = xs[len(xs) - n - back: len(xs) - back] if back else xs[-n:]
    return sum(seg) / n if len(seg) == n else None

def vol(xs, n=60):
    seg = xs[-(n + 1):]
    if len(seg) < n + 1:
        return None
    r = [math.log(seg[i] / seg[i - 1]) for i in range(1, len(seg))]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / len(r))

def ind(h):
    c = [x["close"] for x in h]
    v = [x["volume"] for x in h]
    d = {"close": c[-1], "pct": h[-1]["pct"], "st": h[-1]["st"], "date": h[-1]["date"]}
    d["ma5"], d["ma10"], d["ma20"], d["ma60"] = ma(c, 5), ma(c, 10), ma(c, 20), ma(c, 60)
    d["ma60_prev"] = ma(c, 60, back=10)
    d["ret20"] = c[-1] / c[-21] - 1 if len(c) > 21 else None
    d["vol60"] = vol(c)
    d["vr"] = v[-1] / (sum(v[-6:-1]) / 5) if len(v) >= 6 and sum(v[-6:-1]) > 0 else None
    return d

# ---------------- 策略 ----------------
STRATS = {
    "steady": {"name": "稳健账户", "universe": "hs300", "slots": 3,
               "desc": "沪深300里趋势向上、波动小的股票；亏8%止损，跌破60日线卖出，从最高点回落12%止盈"},
    "aggressive": {"name": "激进账户", "universe": "zz500", "slots": 2,
                   "desc": "中证500里放量上涨的强势股；亏5%止损，跌破10日线卖出，赚15%止盈，10天不涨换股"},
}

def buy_signal(key, d):
    if d["st"] or None in (d["ma5"], d["ma10"], d["ma20"], d["ma60"], d["ma60_prev"], d["ret20"], d["vol60"]):
        return None
    if key == "steady":
        ok = (d["close"] > d["ma20"] > d["ma60"] and d["ma60"] > d["ma60_prev"]
              and 0.02 <= d["ret20"] <= 0.15 and d["close"] <= d["ma20"] * 1.08 and d["pct"] < 9.5)
        if ok:
            return (d["vol60"], f"站上20日、60日均线且60日线向上，20日涨幅{d['ret20']*100:.1f}%，波动低")
    else:
        if d["vr"] is None:
            return None
        ok = (3 <= d["pct"] <= 9 and d["vr"] >= 1.8 and d["close"] > d["ma5"] > d["ma10"] > d["ma20"]
              and d["ret20"] < 0.40)
        if ok:
            return (-d["vr"], f"今日涨{d['pct']:.1f}%，量比{d['vr']:.1f}倍，均线多头排列")
    return None

def sell_signal(key, p, d):
    c = d["close"]
    if key == "steady":
        if c <= p["cost"] * 0.92:
            return "止损：亏损超过8%"
        if d["ma60"] and c < d["ma60"]:
            return "跌破60日均线"
        if p["peak"] >= p["cost"] * 1.10 and c <= p["peak"] * 0.88:
            return "止盈：从最高点回落12%"
    else:
        if c <= p["cost"] * 0.95:
            return "止损：亏损超过5%"
        if c >= p["cost"] * 1.15:
            return "止盈：盈利超过15%"
        if d["ma10"] and c < d["ma10"]:
            return "跌破10日均线"
        if p["days"] >= 10 and c < p["cost"] * 1.03:
            return "持有10天涨幅不足3%，换股"
    return None

# ---------------- 状态 ----------------
def load_state():
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    return {"start_date": None, "last_date": None, "bench_start": None, "bench_last": None,
            "accounts": {k: {"cash": INIT_CASH, "positions": {}, "history": []} for k in STRATS}}

def save_state(s):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)

def log_trades(rows):
    new = not os.path.exists(TRADES)
    with open(TRADES, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["日期", "账户", "操作", "代码", "名称", "股数", "价格", "金额", "费用", "盈亏", "理由"])
        for r in rows:
            w.writerow(r)

# ---------------- 主流程 ----------------
def run(data, today, force=False):
    s = load_state()
    bench = data.hist("sh.000300", today.isoformat(), days=20)
    if not bench:
        print("取不到沪深300数据，跳过")
        return None
    tdate = bench[-1]["date"]  # 以实际有数据的最新交易日为准
    if tdate != today.isoformat() and not force:
        print(f"{today} 不是交易日或数据未更新，跳过")
        return None
    if s["last_date"] and tdate <= s["last_date"]:
        print(f"{tdate} 已运行过，跳过")
        return None
    bclose = bench[-1]["close"]
    if s["start_date"] is None:
        s["start_date"], s["bench_start"] = tdate, bclose
    s["bench_last"] = bclose

    cache, names = {}, {}
    def get(code):
        if code not in cache:
            h = data.hist(code, tdate)
            cache[code] = ind(h) if len(h) >= 62 and h[-1]["date"] == tdate else None
        return cache[code]

    trades, report = [], {}
    for key, cfg in STRATS.items():
        acct = s["accounts"][key]
        uni = data.universe(cfg["universe"])
        names.update(dict(uni))
        acts = []
        # 1) 卖出
        for code, p in list(acct["positions"].items()):
            d = get(code)
            if d is None:
                acts.append(f"{p['name']} 今日无数据（可能停牌），继续持有")
                continue
            p["days"] += 1
            p["peak"] = max(p["peak"], d["close"])
            p["last"] = d["close"]
            why = sell_signal(key, p, d)
            if why and d["pct"] <= -9.5:
                acts.append(f"{p['name']} 触发卖出（{why}）但跌停卖不出，明天再试")
                continue
            if why:
                amt = round(p["shares"] * d["close"], 2)
                f = fee(amt, "sell")
                pnl = round(amt - f - p["shares"] * p["cost"], 2)
                acct["cash"] = round(acct["cash"] + amt - f, 2)
                del acct["positions"][code]
                trades.append([tdate, cfg["name"], "卖出", code, p["name"], p["shares"], d["close"], amt, f, pnl, why])
                acts.append(f"🔴 卖出 {p['name']}({code[3:]}) {p['shares']}股 @ {d['close']}，盈亏 {pnl:+.2f}元｜{why}")
        # 2) 买入
        equity = acct["cash"] + sum(p["shares"] * p.get("last", p["cost"]) for p in acct["positions"].values())
        free = cfg["slots"] - len(acct["positions"])
        if free > 0:
            cands = []
            for code, name in uni:
                if code in acct["positions"] or code.startswith(EXCLUDE_PREFIX):
                    continue
                d = get(code)
                if d is None:
                    continue
                sig = buy_signal(key, d)
                if sig:
                    cands.append((sig[0], code, name, d, sig[1]))
            cands.sort(key=lambda x: x[0])
            slot_money = equity / cfg["slots"]
            for _, code, name, d, why in cands:
                if free <= 0:
                    break
                budget = min(slot_money, acct["cash"])
                shares = int(budget / (d["close"] * 100 * 1.001)) * 100
                if shares < 100:
                    continue
                amt = round(shares * d["close"], 2)
                f = fee(amt, "buy")
                if amt + f > acct["cash"]:
                    continue
                acct["cash"] = round(acct["cash"] - amt - f, 2)
                acct["positions"][code] = {"name": name, "shares": shares, "cost": round((amt + f) / shares, 4),
                                           "entry": tdate, "peak": d["close"], "last": d["close"], "days": 0}
                trades.append([tdate, cfg["name"], "买入", code, name, shares, d["close"], amt, f, "", why])
                acts.append(f"🟢 买入 {name}({code[3:]}) {shares}股 @ {d['close']}｜{why}")
                free -= 1
        if not acts:
            acts.append("今日无操作")
        mv = sum(p["shares"] * p.get("last", p["cost"]) for p in acct["positions"].values())
        eq = round(acct["cash"] + mv, 2)
        acct["history"].append({"date": tdate, "equity": eq})
        report[key] = {"acts": acts, "equity": eq, "cash": acct["cash"]}

    s["last_date"] = tdate
    save_state(s)
    log_trades(trades)
    return s, report, tdate

# ---------------- 报告 ----------------
def pct(a, b):
    return (a / b - 1) * 100 if a and b else 0.0

def build_html(s, report, tdate):
    bret = pct(s["bench_last"], s["bench_start"])
    h = [f"<h2>📊 虚拟炒股日报 {tdate}</h2>",
         f"<p>开始日期：{s['start_date']}｜同期沪深300：<b>{bret:+.2f}%</b></p>"]
    for key, cfg in STRATS.items():
        a, r = s["accounts"][key], report[key]
        ret = pct(r["equity"], INIT_CASH)
        color = "#d4380d" if ret >= 0 else "#389e0d"
        h.append(f"<h3>{cfg['name']}：<span style='color:{color}'>{r['equity']:.2f}元（{ret:+.2f}%）</span></h3>")
        h.append(f"<p style='color:#888;font-size:12px'>规则：{cfg['desc']}</p>")
        h.append("<p><b>今日操作</b><br>" + "<br>".join(r["acts"]) + "</p>")
        rows = "".join(
            f"<tr><td>{p['name']}</td><td>{c[3:]}</td><td>{p['shares']}</td><td>{p['cost']:.2f}</td>"
            f"<td>{p.get('last', p['cost']):.2f}</td><td>{pct(p.get('last', p['cost']), p['cost']):+.2f}%</td>"
            f"<td>{p['entry']}</td></tr>" for c, p in a["positions"].items())
        h.append("<table border='1' cellpadding='4' style='border-collapse:collapse;font-size:13px'>"
                 "<tr><th>名称</th><th>代码</th><th>股数</th><th>成本</th><th>现价</th><th>盈亏</th><th>买入日</th></tr>"
                 + (rows or "<tr><td colspan='7'>空仓</td></tr>") + "</table>")
        h.append(f"<p>现金：{r['cash']:.2f}元</p>")
    h.append("<hr><p style='color:#888;font-size:12px'>模拟盘，按收盘价成交，已计手续费和印花税。"
             "仅用于测试规则，不构成投资建议。</p>")
    return "\n".join(h)

def send_mail(html, tdate):
    snd, pwd = os.environ.get("EMAIL_SENDER"), os.environ.get("EMAIL_PASSWORD")
    rcv = os.environ.get("EMAIL_RECEIVERS") or snd
    if not snd or not pwd:
        print("未配置邮箱，跳过发送")
        return
    msg = MIMEText(html, "html", "utf-8")
    msg["Subject"] = Header(f"🎮 虚拟炒股日报 {tdate}", "utf-8")
    msg["From"] = snd
    msg["To"] = rcv
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as sm:
        sm.starttls()
        sm.login(snd, pwd.replace(" ", ""))
        sm.sendmail(snd, [x.strip() for x in rcv.split(",")], msg.as_string())
    print("邮件已发送")

def main():
    force = os.environ.get("FORCE_RUN", "false").lower() == "true"
    today = (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()
    data = Data()
    try:
        out = run(data, today, force)
    finally:
        data.close()
    if out:
        s, report, tdate = out
        html = build_html(s, report, tdate)
        with open(os.path.join(HERE, "latest_report.html"), "w", encoding="utf-8") as f:
            f.write(html)
        send_mail(html, tdate)

if __name__ == "__main__":
    main()
