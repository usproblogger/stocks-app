"""Universe: every US-listed common stock and ETF (Nasdaq Trader symbol directories), screened for liquidity.

Rebuilt once a week (or when missing / FORCE_UNIVERSE=1). Writes out/cache/universe.json:
  tickers  {ticker: {name, etf, exch, price, adv}}   names that pass the filter
  hourly   the HOURLY_N most liquid of them (replayed on hourly bars; the rest on daily bars)
Filter: last close >= MIN_PRICE and average daily dollar volume over the last 20 sessions >= MIN_ADV.
Resumable: a partial screen is kept in out/cache/screen_partial.json when TIME_BUDGET runs out.
"""
import os, re, sys, time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CACHE, NOW, UA, jload, jsave, over_budget, yf_download

MIN_PRICE = 5.0
MIN_ADV = 25_000_000        # US$ per day, 20-session average
HOURLY_N = 500
BATCH = 400
ALWAYS = ["SPY", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"]
NOT_COMMON = re.compile(r"\b(warrants?|rights?|units?|preferred|preference|notes? due|debentures?|subordinated|"
                        r"depositary shares,? each representing a 1/\d+|trust preferred|%)", re.I)
UPATH = os.path.join(CACHE, "universe.json")
PPATH = os.path.join(CACHE, "screen_partial.json")


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")


def listed():
    out = {}
    nl = fetch_text("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt").splitlines()
    for line in nl[1:]:
        p = line.split("|")
        if len(p) < 8 or line.startswith("File Creation"):
            continue
        s, name, _, test, _, _, etf, nextsh = p[:8]
        if test == "Y" or nextsh == "Y" or NOT_COMMON.search(name) or not s.isalpha():
            continue
        out[s] = {"name": name.strip(), "etf": etf == "Y", "exch": "Nasdaq"}
    ol = fetch_text("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt").splitlines()
    ex = {"A": "NYSE American", "N": "NYSE", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}
    for line in ol[1:]:
        p = line.split("|")
        if len(p) < 8 or line.startswith("File Creation"):
            continue
        s, name, exch, _, etf, _, test, _ = p[:8]
        if test == "Y" or NOT_COMMON.search(name) or not re.fullmatch(r"[A-Z]+(\.[A-Z])?", s):
            continue
        out[s.replace(".", "-")] = {"name": name.strip(), "etf": etf == "Y", "exch": ex.get(exch, exch)}
    return out


def main():
    cur = jload(UPATH)
    if cur and NOW - cur.get("built", 0) < 6.5 * 86400 and os.environ.get("FORCE_UNIVERSE") != "1":
        print(f"universe: {len(cur['tickers'])} tickers (built {cur.get('built_chicago')}), not due")
        return
    part = jload(PPATH) or {}
    if not part.get("listed") or NOW - part.get("started", 0) > 3 * 86400:
        part = {"started": int(NOW), "listed": listed(), "screen": {}}
        jsave(PPATH, part)
    syms = sorted(part["listed"])
    todo = [s for s in syms if s not in part["screen"]]
    print(f"universe: {len(syms)} listed common stocks + ETFs, {len(todo)} left to screen")
    for _ in range(4):
        todo = [s for s in syms if s not in part["screen"]]
        for k in range(0, len(todo), BATCH):
            if over_budget(60):
                jsave(PPATH, part); print("universe: time budget reached, screen resumes next run"); return
            b = todo[k:k + BATCH]
            d = yf_download(b, "1d", period="1mo")
            if len(d) < 0.5 * len(b):
                # Yahoo usually answers ~99% of a batch; far fewer means it is throttling. Count a miss, retry later.
                tries = part.setdefault("tries", {})
                for s in b:
                    if s not in d:
                        tries[s] = tries.get(s, 0) + 1
                print(f"universe: Yahoo answered {len(d)} of {len(b)}; pausing")
                time.sleep(30)
            for s in b:
                if s not in d and part.get("tries", {}).get(s, 0) and part["tries"][s] < 3:
                    continue
                bars = [x for x in d.get(s, []) if x[0] + 86400 <= NOW][-20:]   # completed sessions only
                if len(bars) < 10:
                    part["screen"][s] = None; continue
                part["screen"][s] = [bars[-1][4], round(sum(x[4] * x[5] for x in bars) / len(bars))]
            jsave(PPATH, part)
            time.sleep(1)
    keep = {}
    for s, v in part["screen"].items():
        if v and ((v[0] >= MIN_PRICE and v[1] >= MIN_ADV) or s in ALWAYS):
            keep[s] = {**part["listed"][s], "price": v[0], "adv": v[1]}
    ranked = sorted(keep, key=lambda s: -keep[s]["adv"])
    hourly = sorted(set(ranked[:HOURLY_N]) | set(ALWAYS))
    from common import chi
    res = {"built": int(NOW), "built_chicago": chi(NOW), "listed": len(syms),
           "screened_with_data": sum(1 for v in part["screen"].values() if v),
           "filter": {"min_price": MIN_PRICE, "min_avg_dollar_volume_20d": MIN_ADV, "hourly_top_n_by_dollar_volume": HOURLY_N},
           "counts": {"tickers": len(keep), "stocks": sum(1 for v in keep.values() if not v["etf"]),
                      "etfs": sum(1 for v in keep.values() if v["etf"]), "hourly": len(hourly), "daily": len(keep) - len(hourly)},
           "tickers": keep, "hourly": hourly}
    jsave(UPATH, res)
    os.remove(PPATH)
    print("universe:", res["counts"])


if __name__ == "__main__":
    main()
