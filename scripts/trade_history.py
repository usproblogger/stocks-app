"""Trades as games: every trade setup is one row, scored by each method, graded W/L on later regular-hours bars.

Adapted from forex-app's scripts/trade_history.py. Reads out/cache/{universe,daily.json.gz,hourly.json.gz,sectors,earnings}
and data/trades_real.json. Writes out/trades.json (open + real + latest graded) and out/trades_history.json (all graded).

Simulated: the most liquid tickers (universe "hourly") replay on hourly bars, the rest on daily bars; each ticker uses one
timeframe. A signal on bar i uses only bars up to and including bar i. Entry = that bar's close, made worse by COST
(spread + slippage: 0.02% per side for the hourly set, 0.05% for the
daily set; commission is $0). Setups whose stop is closer than 10x that cost are skipped (cash-like and bond ETFs). Stop = 1.5 x ATR and target = 3 x ATR of that timeframe, measured from the entry.
Grading uses later bars only: a bar that opens past the stop (overnight gap) fills at its open; one that opens past the
target fills at its open too; otherwise stop touched = L, target touched = W, both in one bar = L. Exits also pay COST.
One open trade per ticker per method at a time. Context scores use daily bars of sessions closed by the entry time.
Real: data/trades_real.json (ticker, side, entry, stop, target, open time, result; never size, balance or account).
"""
import bisect, os, sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CACHE, CHI, NOW, OUT, ROOT, bar_end, chi, jload, jsave
from indicators import atr_series, rsi_series, sma_series

METHODS = ("bos_retest", "trend_pullback", "mean_reversion")
CONTEXT = ("rel_strength", "sector_trend", "market_trend", "earnings_risk")
STOP_ATR, TARGET_ATR = 1.5, 3.0
COST = {"1h": 0.0002, "1d": 0.0005}   # spread + slippage per side, as a share of price; $0 commission.
                                      # 0.02% for the hourly set (the most traded names), 0.05% for the rest.
MIN_RISK_COSTS = 10    # skip setups whose stop is closer than 10x the per-side cost (costs would eat the trade)
RS_LOOKBACK = 63       # sessions (about 3 months)


def clamp(x, a=0.0, b=100.0):
    return max(a, min(b, x))


uni = jload(os.path.join(CACHE, "universe.json"), {}) or {}
INFO = uni.get("tickers", {})
HOURLY = set(uni.get("hourly", []))
DAILY = (jload(os.path.join(CACHE, "daily.json.gz"), {}) or {}).get("bars", {})
HBARS = (jload(os.path.join(CACHE, "hourly.json.gz"), {}) or {}).get("bars", {})
SECTORS = jload(os.path.join(CACHE, "sectors.json"), {}) or {}
EARN = jload(os.path.join(CACHE, "earnings.json"), {}) or {}


def candles(t, tf):
    src = HBARS if tf == "1h" else DAILY
    return [{"t": b[0], "end": bar_end(b[0], tf), "o": b[1], "h": b[2], "l": b[3], "c": b[4]} for b in src.get(t, [])
            if bar_end(b[0], tf) <= NOW]


# ---------- daily context (sessions closed by a given time) ----------
class Daily:
    def __init__(self, t):
        c = candles(t, "1d")
        self.ends = [x["end"] for x in c]
        self.close = [x["c"] for x in c]
        a20, a50 = sma_series(self.close, 20), sma_series(self.close, 50)
        self.state = [None if a50[k] is None else
                      "up" if x > a20[k] > a50[k] else "down" if x < a20[k] < a50[k] else "lean_up" if x > a50[k] else "lean_down"
                      for k, x in enumerate(self.close)]

    def idx(self, ts):
        return bisect.bisect_right(self.ends, ts) - 1

    def trend(self, ts):
        k = self.idx(ts)
        return self.state[k] if k >= 0 else None

    def ret(self, ts, n=RS_LOOKBACK):
        k = self.idx(ts)
        return self.close[k] / self.close[k - n] - 1 if k >= n else None


DCTX = {}
def dctx(t):
    if t not in DCTX:
        DCTX[t] = Daily(t)
    return DCTX[t]


def trend_score(st, buy):
    if st is None:
        return None
    s = {"up": 85, "lean_up": 62, "lean_down": 38, "down": 15}[st]
    return s if buy else 100 - s


EARN_T = {t: v.get("dates", []) for t, v in EARN.items()}


def context(t, ts, buy):
    out = {}
    spy = dctx("SPY")
    r, rs = dctx(t).ret(ts), spy.ret(ts)
    if r is not None and rs is not None and t != "SPY":
        out["rel_strength"] = clamp(50 + 150 * (r - rs) * (1 if buy else -1), 5, 95)
    sec = (SECTORS.get(t) or {}).get("etf")
    if sec and sec != t:
        out["sector_trend"] = trend_score(dctx(sec).trend(ts), buy)
    out["market_trend"] = trend_score(spy.trend(ts), buy)
    if not INFO.get(t, {}).get("etf") and EARN_T.get(t):
        ds = EARN_T[t]
        k = bisect.bisect_left(ds, ts - 12 * 3600)
        d = (ds[k] - ts) / 86400 if k < len(ds) else None
        out["earnings_risk"] = 90 if d is None or d > 7 else 60 if d > 3 else 35 if d > 1 else 15
    return {k: int(round(v)) for k, v in out.items() if v is not None}


# ---------- methods (same rules as forex-app) ----------
def structure_signals(c, L=2):
    n = len(c); last_h = last_l = None; out = []
    def rng(i):
        k0 = max(0, i - 13); return sum(c[k]["h"] - c[k]["l"] for k in range(k0, i + 1)) / (i + 1 - k0)
    for i in range(n):
        p = i - L
        if p >= L:
            if all(c[p]["h"] > c[p - k]["h"] and c[p]["h"] >= c[p + k]["h"] for k in range(1, L + 1)):
                last_h = (p, c[p]["h"])
            if all(c[p]["l"] < c[p - k]["l"] and c[p]["l"] <= c[p + k]["l"] for k in range(1, L + 1)):
                last_l = (p, c[p]["l"])
        if last_h and c[i]["c"] > last_h[1]:
            lvl = last_h[1]
            for j in range(i + 1, min(n, i + 12)):
                if c[j]["l"] <= lvl + 0.25 * rng(j) and c[j]["c"] >= lvl: out.append(("buy", j, lvl, i)); break
                if c[j]["c"] < lvl: break
            last_h = None
        elif last_l and c[i]["c"] < last_l[1]:
            lvl = last_l[1]
            for j in range(i + 1, min(n, i + 12)):
                if c[j]["h"] >= lvl - 0.25 * rng(j) and c[j]["c"] <= lvl: out.append(("sell", j, lvl, i)); break
                if c[j]["c"] > lvl: break
            last_l = None
    return out


def method_signals(c, ind):
    atr, s20, s50, rsi = ind["atr"], ind["s20"], ind["s50"], ind["rsi"]
    sig = {}
    def add(i, side, m, score):
        sig.setdefault(i, {}).setdefault(side, {})[m] = int(round(clamp(score)))
    for side, j, lvl, i in structure_signals(c):
        a = atr[j]
        if a:
            add(j, side, "bos_retest", 40 + 40 * min(1, abs(c[i]["c"] - lvl) / a) + 20 * (1 - min(1, (j - i) / 12)))
    for i in range(51, len(c)):
        a = atr[i]
        if not a or s50[i] is None or s20[i] is None or s20[i - 1] is None:
            continue
        x, px = c[i], c[i - 1]
        if s20[i] > s50[i] and x["l"] <= s20[i] < x["c"] and px["l"] > s20[i - 1]:
            add(i, "buy", "trend_pullback", 40 + 40 * min(1, (s20[i] - s50[i]) / a / 3) + 20 * min(1, (x["c"] - s20[i]) / (0.5 * a)))
        elif s20[i] < s50[i] and x["h"] >= s20[i] > x["c"] and px["h"] < s20[i - 1]:
            add(i, "sell", "trend_pullback", 40 + 40 * min(1, (s50[i] - s20[i]) / a / 3) + 20 * min(1, (s20[i] - x["c"]) / (0.5 * a)))
        if rsi[i] is not None and rsi[i - 1] is not None:
            if rsi[i] < 25 <= rsi[i - 1]:
                add(i, "buy", "mean_reversion", 40 + 30 * min(1, (25 - rsi[i]) / 10) + 30 * min(1, (s20[i] - x["c"]) / a / 3))
            elif rsi[i] > 75 >= rsi[i - 1]:
                add(i, "sell", "mean_reversion", 40 + 30 * min(1, (rsi[i] - 75) / 10) + 30 * min(1, (x["c"] - s20[i]) / a / 3))
    return sig


def composite(scores, n_methods):
    m = [scores[k] for k in METHODS if scores.get(k) is not None]
    x = [scores[k] for k in CONTEXT if scores.get(k) is not None]
    if not m and not x:
        return None
    v = 0.6 * sum(m) / len(m) + 0.4 * sum(x) / len(x) if m and x else sum(m or x) / len(m or x)
    return int(round(clamp(v + 4 * max(0, n_methods - 1))))


def grade(c, start, buy, entry, stop, tgt):
    """Returns (result, exit_index, exit_price) or ('Open', None, None)."""
    for k in range(start, len(c)):
        x = c[k]
        if (x["o"] <= stop) if buy else (x["o"] >= stop):
            return "L", k, x["o"]
        if (x["o"] >= tgt) if buy else (x["o"] <= tgt):
            return "W", k, x["o"]
        if (x["l"] <= stop) if buy else (x["h"] >= stop):
            return "L", k, stop
        if (x["h"] >= tgt) if buy else (x["l"] <= tgt):
            return "W", k, tgt
    return "Open", None, None


def r_mult(buy, entry, exit_px, risk, cost):
    fill = exit_px * (1 - cost) if buy else exit_px * (1 + cost)
    return round(((fill - entry) if buy else (entry - fill)) / risk, 2)


def p2(x):
    return round(x, 2) if x >= 1 else round(x, 4)


# ---------------- simulated ----------------
sim = []; LAST = {}; CAND = {}; skipped = 0
tickers = sorted(INFO)
for t in tickers:
    tf = "1h" if t in HOURLY and t in HBARS else "1d"
    c = candles(t, tf)
    if len(c) < 120:
        continue
    CAND[t] = (tf, c)
    LAST[t] = c[-1]["c"]
    closes = [x["c"] for x in c]
    ind = {"atr": atr_series(c), "s20": sma_series(closes, 20), "s50": sma_series(closes, 50), "rsi": rsi_series(closes)}
    sig = method_signals(c, ind)
    busy = {m: -1 for m in METHODS}
    etf = bool(INFO[t].get("etf"))
    for i in sorted(sig):
        a = ind["atr"][i]
        if not a:
            continue
        for side, ms in sig[i].items():
            free = {m: s for m, s in ms.items() if busy[m] is not None and i > busy[m]}
            if not free:
                continue
            buy = side == "buy"; cost = COST[tf]
            risk = STOP_ATR * a
            if risk < MIN_RISK_COSTS * cost * c[i]["c"]:
                skipped += 1; continue
            entry = c[i]["c"] * (1 + cost if buy else 1 - cost)
            stop = entry - risk if buy else entry + risk
            tgt = entry + TARGET_ATR * a if buy else entry - TARGET_ATR * a
            res, k, px = grade(c, i + 1, buy, entry, stop, tgt)
            for m in free:
                busy[m] = None if res == "Open" else k
            opened = c[i]["end"]
            scores = dict(free); scores.update(context(t, opened, buy))
            row = {"tk": t, "etf": etf, "tf": tf, "src": "Simulated", "side": "Buy" if buy else "Sell",
                   "entry": p2(entry), "stop": p2(stop), "target": p2(tgt), "opened_chicago": chi(opened),
                   "by": sorted(free), "scores": scores, "result": res}
            if res != "Open":
                row["closed_chicago"] = chi(c[k]["end"]); row["r"] = r_mult(buy, entry, px, risk, cost)
                row["gap"] = px not in (stop, tgt)
            sim.append(row)

# ---------------- real ----------------
real_src = jload(os.path.join(ROOT, "data", "trades_real.json"), {}) or {}
real = []
for tr in real_src.get("trades", []):
    t = tr["ticker"].upper().replace(".", "-"); buy = tr["side"].lower() == "buy"
    opened = int(datetime.strptime(tr["opened_chicago"], "%Y-%m-%d %H:%M").replace(tzinfo=CHI).timestamp())
    row = {"id": "R|" + str(tr.get("id")), "tk": t, "etf": bool(INFO.get(t, {}).get("etf")), "tf": "", "src": "Real",
           "side": "Buy" if buy else "Sell", "entry": tr["entry"], "stop": tr.get("stop"), "target": tr.get("target"),
           "opened_chicago": chi(opened), "opened_note": tr.get("opened_note"), "by": [], "scores": {}, "result": "Open"}
    tf, c = CAND.get(t) or (("1h", candles(t, "1h")) if t in HBARS else ("1d", candles(t, "1d")))
    if c:
        LAST[t] = c[-1]["c"]
        k_open = bisect.bisect_right([x["end"] for x in c], opened) - 1
        if k_open > 60:
            cc = c[:k_open + 1]
            closes = [x["c"] for x in cc]
            ind = {"atr": atr_series(cc), "s20": sma_series(closes, 20), "s50": sma_series(closes, 50), "rsi": rsi_series(closes)}
            sig = method_signals(cc, ind)
            look = 7 if tf == "1h" else 1   # signals in the last session up to the open time
            for i in range(max(0, k_open - look + 1), k_open + 1):
                for m, s in sig.get(i, {}).get("buy" if buy else "sell", {}).items():
                    row["scores"][m] = max(s, row["scores"].get(m, 0))
            row["by"] = sorted(row["scores"])
    row["scores"].update(context(t, opened, buy))
    manual = (tr.get("result") or "Open").upper()
    if manual in ("W", "L"):
        row["result"] = manual; row["closed_chicago"] = tr.get("closed_chicago"); row["graded_by"] = "Hark (broker)"
    elif c and tr.get("stop") and tr.get("target"):
        k0 = bisect.bisect_left([x["t"] for x in c], opened)
        res, k, px = grade(c, k0, buy, tr["entry"], tr["stop"], tr["target"])
        if res != "Open":
            row["result"] = res; row["closed_chicago"] = chi(c[k]["end"]); row["graded_by"] = "prices (Yahoo); confirm with the broker"
    if row["result"] in ("W", "L") and tr.get("stop") and tr.get("target"):
        risk = abs(tr["entry"] - tr["stop"])
        row["r"] = (round(abs(tr["target"] - tr["entry"]) / risk, 2) if row["result"] == "W" else -1.0) if risk else None
    real.append(row)

for row in sim + real:
    row["composite"] = composite(row["scores"], len(row["by"]))
    if row["result"] == "Open":
        row["last"] = p2(LAST[row["tk"]]) if row["tk"] in LAST else None


def record(rows):
    w = sum(1 for r in rows if r["result"] == "W"); l = sum(1 for r in rows if r["result"] == "L")
    net = sum(r.get("r") or 0 for r in rows if r["result"] in ("W", "L"))
    return {"w": w, "l": l, "open": sum(1 for r in rows if r["result"] == "Open"),
            "win_rate": round(100 * w / (w + l), 1) if w + l else None, "net_r": round(net, 1),
            "avg_r": round(net / (w + l), 3) if w + l else None}


graded = [r for r in sim if r["result"] != "Open"]
summary = {
    "simulated": {**record(sim), "trades": len(sim),
                  "from": min((r["opened_chicago"] for r in sim), default=None), "to": max((r["opened_chicago"] for r in sim), default=None),
                  "by_method": {m: record([r for r in sim if m in r["by"]]) for m in METHODS},
                  "by_timeframe": {tf: record([r for r in sim if r["tf"] == tf]) for tf in ("1h", "1d")},
                  "by_type": {"Stock": record([r for r in sim if not r["etf"]]), "ETF": record([r for r in sim if r["etf"]])},
                  "by_composite": {b: record([r for r in sim if r["composite"] is not None and lo <= r["composite"] < hi])
                                   for b, lo, hi in (("70+", 70, 101), ("60-69", 60, 70), ("50-59", 50, 60), ("under 50", 0, 50))},
                  "gap_fills": sum(1 for r in graded if r.get("gap")), "skipped_stop_too_tight": skipped},
    "real": {**record(real), "trades": len(real)},
}
shorts = [r for r in sim if r["side"] == "Sell"]
summary["short"] = {**record(shorts), "trades": len(shorts),
                    "by_method": {m: record([r for r in shorts if m in r["by"]]) for m in METHODS},
                    "by_timeframe": {tf: record([r for r in shorts if r["tf"] == tf]) for tf in ("1h", "1d")},
                    "by_type": {"Stock": record([r for r in shorts if not r["etf"]]), "ETF": record([r for r in shorts if r["etf"]])},
                    "by_composite": {b: record([r for r in shorts if r["composite"] is not None and lo <= r["composite"] < hi])
                                     for b, lo, hi in (("70+", 70, 101), ("60-69", 60, 70), ("50-59", 50, 60), ("under 50", 0, 50))},
                    "by_market": {b: record([r for r in shorts if (r["scores"].get("market_trend") is not None) and lo <= r["scores"]["market_trend"] < hi])
                                  for b, lo, hi in (("market falling (50+)", 50, 101), ("market rising (under 50)", 0, 50))}}
summary["long"] = record([r for r in sim if r["side"] == "Buy"])
uc = uni.get("counts", {})
rules = {"stop_atr": STOP_ATR, "target_atr": TARGET_ATR, "cost_per_side_pct": {k: v * 100 for k, v in COST.items()}, "commission": 0,
         "min_stop_in_costs": MIN_RISK_COSTS,
         "universe": {"built_chicago": uni.get("built_chicago"), "listed": uni.get("listed"), **uni.get("filter", {}), **uc,
                      "replayed": len(CAND), "replayed_hourly": sum(1 for v in CAND.values() if v[0] == "1h"),
                      "replayed_daily": sum(1 for v in CAND.values() if v[0] == "1d")}}
recent = sorted(graded, key=lambda r: r["opened_chicago"], reverse=True)[:1500]
recent_short = sorted([r for r in graded if r["side"] == "Sell"], key=lambda r: r["opened_chicago"], reverse=True)[:1500]
open_sim = [r for r in sim if r["result"] == "Open"]
jsave(os.path.join(OUT, "trades.json"), {"generated": int(NOW), "generated_chicago": chi(NOW), "summary": summary, "rules": rules,
                                         "real": real, "simulated_open": open_sim, "simulated_recent": recent, "simulated_recent_short": recent_short,
                                         "simulated_graded_total": len(graded)})
COLS = ["tk", "etf", "tf", "side", "entry", "stop", "target", "opened_chicago", "by", *METHODS, *CONTEXT, "composite", "result", "closed_chicago", "r"]
rows = [[r["tk"], 1 if r["etf"] else 0, r["tf"], r["side"], r["entry"], r["stop"], r["target"], r["opened_chicago"], ",".join(r["by"]),
         *[r["scores"].get(k) for k in METHODS + CONTEXT], r["composite"], r["result"], r["closed_chicago"], r["r"]] for r in graded]
jsave(os.path.join(OUT, "trades_history.json"), {"generated": int(NOW), "cols": COLS, "rows": rows})
s = summary["simulated"]
print(f"trades: simulated {s['trades']} ({s['w']}-{s['l']}, {s['win_rate']}%, net {s['net_r']}R, open {s['open']}, "
      f"{s['from']} to {s['to']}); real {len(real)}; replayed {rules['universe']['replayed']} tickers "
      f"({rules['universe']['replayed_hourly']} hourly, {rules['universe']['replayed_daily']} daily)")
for m in METHODS:
    print("  ", m, s["by_method"][m])
