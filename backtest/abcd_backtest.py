# -*- coding: utf-8 -*-
"""
abcd战法 历史回测（主板，2023-01 至今）
模式Ⅱ 哈药：底部涨停a → 约2个月调整b(25-70个交易日，期间无涨停、不创新高) → c涨停 → d次日开盘买
模式Ⅲ 金健：底部连板a(>=2板) → b一根阴线 → c涨停封死 → d第3天开盘买
模式Ⅳ 昂利康：底部两板a(=2板) → b 2-5天调整(无涨停) → c涨停封死 → d次日开盘买
买入：d日开盘价，高开>4%不买，一字涨停买不到
卖出：持有期间，某天开盘没有涨停就按开盘价卖（9:25走人）；一字跌停卖不出则顺延；最多持有10天
底部：a启动前收盘价不高于近480个交易日最低价的 1+BOTTOM 倍（默认30%）
仅做模拟研究，不构成投资建议。
"""
import os, sys, csv, json, math, datetime as dt, argparse

START = "2020-06-01"      # 取数起点（留出2年算底部）
TEST_START = "2023-01-01"  # 统计起点
REGIMES = [("2023-01-01", "2024-09-23", "①2023.1-2024.9 震荡下行"),
           ("2024-09-24", "2026-09-24", "②2024.9.24-2026.9.24 上升期"),
           ("2026-09-25", "2099-12-31", "③2026.9.25至今 下行")]
FEE = 0.0015  # 往返手续费+印花税约0.15%

def lim_up(pre, st=False):
    return round(pre * (1.05 if st else 1.10) + 1e-9, 2)

def lim_dn(pre, st=False):
    return round(pre * (0.95 if st else 0.90) + 1e-9, 2)

def is_up(r):
    return r["close"] >= lim_up(r["pre"], r["st"]) - 0.001

# ---------------- 数据 ----------------
def fetch_all(codes, end):
    import baostock as bs
    bs.login()
    out = {}
    for i, (code, name) in enumerate(codes):
        for attempt in range(3):
            try:
                rs = bs.query_history_k_data_plus(
                    code, "date,open,high,low,close,preclose,tradestatus,isST",
                    start_date=START, end_date=end, frequency="d", adjustflag="3")
                rows = []
                while rs.error_code == "0" and rs.next():
                    r = rs.get_row_data()
                    if r[6] != "1" or not r[1] or not r[5]:
                        continue
                    rows.append({"date": r[0], "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                                 "close": float(r[4]), "pre": float(r[5]), "st": r[7] == "1"})
                out[code] = (name, rows)
                break
            except Exception as e:
                print("retry", code, e, flush=True)
                try:
                    bs.logout(); bs.login()
                except Exception:
                    pass
        if i % 200 == 0:
            print(f"{i}/{len(codes)} {code}", flush=True)
    bs.logout()
    return out

def stock_list():
    import baostock as bs
    bs.login()
    rs = bs.query_stock_basic()
    codes = []
    while rs.error_code == "0" and rs.next():
        r = rs.get_row_data()  # code, code_name, ipoDate, outDate, type, status
        c = r[0]
        if r[4] != "1":
            continue
        if c.startswith("sh.60") or c.startswith("sz.000") or c.startswith("sz.001") or c.startswith("sz.002") or c.startswith("sz.003"):
            if r[3] and r[3] < TEST_START:
                continue
            codes.append((c, r[1]))
    bs.logout()
    return sorted(codes)

# ---------------- 形态识别 ----------------
def bottom_ok(rows, i, pct):
    """i 为 a 启动前一天的下标"""
    lo = min(r["low"] for r in rows[max(0, i - 480): i + 1])
    return rows[i]["close"] <= lo * (1 + pct)

def run_len_up(rows, end):
    n = 0
    k = end
    while k >= 0 and is_up(rows[k]):
        n += 1
        k -= 1
    return n

def find_signals(code, name, rows, bottom_pct):
    """返回所有 d 日信号：(mode, d_idx, a_start_idx, c_idx)"""
    sigs = []
    n = len(rows)
    ups = [is_up(r) for r in rows]
    for c in range(3, n - 1):
        if not ups[c] or rows[c]["st"]:
            continue
        if ups[c - 1]:
            continue  # c 必须是调整后的首个涨停
        d = c + 1
        if rows[d]["date"] < TEST_START:
            continue
        # 模式Ⅲ：c-1 为一根阴线，c-2 往前为连板(>=2)
        b = c - 1
        if rows[b]["close"] < rows[b]["open"] and not ups[b]:
            L = run_len_up(rows, b - 1)
            if L >= 2:
                a0 = b - L
                if a0 - 1 >= 0 and bottom_ok(rows, a0 - 1, bottom_pct):
                    sigs.append(("Ⅲ金健", d, a0, c))
                    continue
        # 模式Ⅳ：b 为 2-5 天无涨停调整，之前恰好两板
        hit = False
        for blen in range(2, 6):
            bend = c - 1
            bstart = c - blen
            if bstart - 1 < 1:
                break
            if any(ups[k] for k in range(bstart, bend + 1)):
                break
            if ups[bstart - 1]:
                L = run_len_up(rows, bstart - 1)
                if L == 2:
                    a0 = bstart - 2
                    if a0 - 1 >= 0 and bottom_ok(rows, a0 - 1, bottom_pct) and \
                            min(rows[k]["close"] for k in range(bstart, bend + 1)) >= rows[a0 - 1]["close"]:
                        sigs.append(("Ⅳ昂利康", d, a0, c))
                        hit = True
                break
        if hit:
            continue
        # 模式Ⅱ：b 为 25-70 天无涨停调整，期间不创新高，之前有一个底部涨停 a
        k = c - 1
        while k >= 0 and not ups[k] and c - k <= 70:
            k -= 1
        blen = c - 1 - k
        if k >= 1 and ups[k] and 25 <= blen <= 70:
            L = run_len_up(rows, k)
            a0 = k - L + 1
            apeak = rows[k]["close"]
            if a0 - 1 >= 0 and bottom_ok(rows, a0 - 1, bottom_pct) and \
                    max(rows[j]["close"] for j in range(k + 1, c)) <= apeak and L <= 3:
                sigs.append(("Ⅱ哈药", d, a0, c))
    return sigs

# ---------------- 交易模拟 ----------------
def simulate(rows, d, c):
    rd, rc = rows[d], rows[c]
    gap = rd["open"] / rc["close"] - 1
    if gap > 0.04:
        return None, f"高开{gap*100:.1f}%不买"
    if rd["open"] >= lim_up(rd["pre"], rd["st"]) - 0.001:
        return None, "一字板买不到"
    buy = rd["open"]
    k = d + 1
    held = 0
    while k < len(rows):
        r = rows[k]
        held += 1
        if r["open"] >= lim_up(r["pre"], r["st"]) - 0.001 and held < 10:
            k += 1
            continue  # 开盘涨停，继续拿
        if r["open"] <= lim_dn(r["pre"], r["st"]) + 0.001 and r["high"] <= lim_dn(r["pre"], r["st"]) + 0.001:
            k += 1
            continue  # 一字跌停卖不出
        sell = r["open"]
        return {"buy_date": rd["date"], "buy": buy, "sell_date": r["date"], "sell": sell,
                "days": held, "gap": gap, "ret": sell / buy - 1 - FEE}, None
    return None, "数据结束未卖出"

# ---------------- 主流程 ----------------
def scan(shard, nshard, end, outdir):
    codes = stock_list()
    mine = codes[shard::nshard]
    print("stocks", len(codes), "mine", len(mine), flush=True)
    data = fetch_all(mine, end)
    os.makedirs(outdir, exist_ok=True)
    trades, skips = [], []
    for bp in (0.30, 0.50):
        for code, (name, rows) in data.items():
            if len(rows) < 60:
                continue
            for mode, d, a0, c in find_signals(code, name, rows, bp):
                t, why = simulate(rows, d, c)
                base = {"bottom": bp, "mode": mode, "code": code, "name": name,
                        "a_date": rows[a0]["date"], "c_date": rows[c]["date"], "d_date": rows[d]["date"]}
                if t:
                    base.update(t)
                    trades.append(base)
                else:
                    base["reason"] = why
                    skips.append(base)
    with open(os.path.join(outdir, f"trades_{shard}.json"), "w", encoding="utf-8") as f:
        json.dump({"trades": trades, "skips": skips}, f, ensure_ascii=False)
    print("done", len(trades), "trades", len(skips), "skips", flush=True)

def regime(date):
    for s, e, name in REGIMES:
        if s <= date <= e:
            return name
    return "?"

def stats(ts):
    if not ts:
        return {"n": 0}
    rs = sorted(t["ret"] for t in ts)
    n = len(rs)
    return {"n": n, "win": sum(1 for r in rs if r > 0) / n, "avg": sum(rs) / n, "med": rs[n // 2],
            "max": rs[-1], "min": rs[0], "big": sum(1 for r in rs if r >= 0.2) / n}

def monthly_once(ts):
    """每月最多出手一次：取当月第一个信号；复利"""
    seen, eq, picks = set(), 1.0, []
    for t in sorted(ts, key=lambda x: (x["buy_date"], x["code"])):
        m = t["buy_date"][:7]
        if m in seen:
            continue
        seen.add(m)
        eq *= 1 + t["ret"]
        picks.append(t)
    return eq - 1, picks

def pct(x):
    return f"{x*100:+.1f}%"

def report(indir, outdir):
    trades, skips = [], []
    for fn in sorted(os.listdir(indir)):
        if fn.startswith("trades_") and fn.endswith(".json"):
            with open(os.path.join(indir, fn), encoding="utf-8") as f:
                j = json.load(f)
            trades += j["trades"]
            skips += j["skips"]
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "trades.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["底部标准", "模式", "代码", "名称", "a日", "c日", "买入日", "买价", "卖出日", "卖价", "持有天", "d开盘涨幅", "收益", "阶段"])
        for t in sorted(trades, key=lambda x: (x["bottom"], x["buy_date"])):
            w.writerow([t["bottom"], t["mode"], t["code"], t["name"], t["a_date"], t["c_date"], t["buy_date"], t["buy"],
                        t["sell_date"], t["sell"], t["days"], f"{t['gap']*100:.2f}%", f"{t['ret']*100:.2f}%", regime(t["buy_date"])])
    summary = {}
    lines = ["# abcd战法 历史回测结果", "",
             f"数据：沪深主板全部股票（含已退市），{TEST_START} 至今，不复权日线（baostock）。",
             "规则：d日开盘买（高开>4%不买，一字板买不到）；之后某天开盘没涨停就按开盘价卖；最多拿10天；已扣0.15%手续费。", ""]
    for bp in (0.30, 0.50):
        T = [t for t in trades if t["bottom"] == bp]
        lines.append(f"## 底部标准：离近2年最低点不超过{int(bp*100)}%")
        lines.append("")
        lines.append("| 模式 | 阶段 | 次数 | 胜率 | 平均每笔 | 中位数 | 涨20%以上占比 | 最好 | 最差 | 每月只做1次(复利) |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for mode in ("Ⅱ哈药", "Ⅲ金健", "Ⅳ昂利康", "全部"):
            for _, _, rg in REGIMES:
                sub = [t for t in T if (mode == "全部" or t["mode"] == mode) and regime(t["buy_date"]) == rg]
                s = stats(sub)
                summary[f"{bp}|{mode}|{rg}"] = s
                if s["n"] == 0:
                    lines.append(f"| {mode} | {rg} | 0 | - | - | - | - | - | - | - |")
                    continue
                mo, _ = monthly_once(sub)
                lines.append(f"| {mode} | {rg} | {s['n']} | {s['win']*100:.0f}% | {pct(s['avg'])} | {pct(s['med'])} | "
                             f"{s['big']*100:.0f}% | {pct(s['max'])} | {pct(s['min'])} | {pct(mo)} |")
        lines.append("")
    # 他点名的例子
    names = ["金健米业", "渝三峡", "龙版传媒", "哈药股份", "国芳集团", "昂利康", "一鸣食品", "亚盛集团", "通化金马", "神奇制药"]
    lines.append("## 笔记里点名的股票（底部30%标准）")
    lines.append("")
    lines.append("| 名称 | 模式 | c日 | 买入日 | 卖出日 | 收益 |")
    lines.append("|---|---|---|---|---|---|")
    found = False
    for t in sorted([t for t in trades if t["bottom"] == 0.30 and any(n in t["name"] for n in names)], key=lambda x: x["buy_date"]):
        found = True
        lines.append(f"| {t['name']} | {t['mode']} | {t['c_date']} | {t['buy_date']} | {t['sell_date']} | {pct(t['ret'])} |")
    for s in [s for s in skips if s["bottom"] == 0.30 and any(n in s["name"] for n in names)]:
        found = True
        lines.append(f"| {s['name']} | {s['mode']} | {s['c_date']} | {s['d_date']} | 未成交 | {s['reason']} |")
    if not found:
        lines.append("| （没有识别到） | | | | | |")
    lines.append("")
    hitnames = {t["name"] for t in trades + skips if t["bottom"] == 0.30}
    missing = [n for n in names if not any(n in h for h in hitnames)]
    if missing:
        lines.append("没有被程序识别到的点名股票：" + "、".join(missing) + "（说明程序规则和他看图的判断有差别，需要他帮忙核对）")
        lines.append("")
    sk = {}
    for s in skips:
        if s["bottom"] == 0.30:
            key = "高开超过4%" if s["reason"].startswith("高开") else s["reason"]
            sk[key] = sk.get(key, 0) + 1
    lines.append("未成交的信号：" + "，".join(f"{k} {v}次" for k, v in sk.items()))
    lines.append("")
    lines.append("仅为历史模拟研究，不构成投资建议。历史结果不代表未来。")
    md = "\n".join(lines)
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print(md)
    return md

def send(md):
    import smtplib, html as H
    from email.mime.text import MIMEText
    from email.header import Header
    snd, pwd = os.environ.get("EMAIL_SENDER"), os.environ.get("EMAIL_PASSWORD")
    rcv = os.environ.get("EMAIL_RECEIVERS") or snd
    if not snd or not pwd:
        return
    body = "<pre style='font-size:13px;white-space:pre-wrap'>" + H.escape(md) + "</pre>"
    msg = MIMEText(body, "html", "utf-8")
    msg["Subject"] = Header("📈 abcd战法 历史回测结果", "utf-8")
    msg["From"], msg["To"] = snd, rcv
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as sm:
        sm.starttls()
        sm.login(snd, pwd.replace(" ", ""))
        sm.sendmail(snd, [x.strip() for x in rcv.split(",")], msg.as_string())

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--dir", default="bt_out")
    ap.add_argument("--out", default="backtest")
    a = ap.parse_args()
    end = (dt.datetime.utcnow() + dt.timedelta(hours=8)).date().isoformat()
    if a.cmd == "scan":
        scan(a.shard, a.n, end, a.dir)
    else:
        md = report(a.dir, a.out)
        send(md)
