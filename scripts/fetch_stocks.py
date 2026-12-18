"""Candles, sectors and earnings dates for the universe, kept incrementally in out/cache/ (published on the `data` branch).

  daily.json.gz    every universe ticker (plus real-trade tickers), ~2 years of regular-session daily bars
  hourly.json.gz   the hourly subset (universe.json "hourly"), ~2 years of regular-hours hourly bars (Yahoo's limit is 730 days)
  sectors.json     stock -> SPDR sector ETF, from the SEC industry code (data.sec.gov submissions); ETFs have none
  earnings.json    stock -> past and upcoming earnings dates (Yahoo), refreshed a slice at a time
Bars are [start, open, high, low, close], split-adjusted (Yahoo). Bars still forming are dropped.
A ticker whose stored closes no longer match Yahoo's (a split since the last fetch) is re-downloaded in full.
"""
import json, os, sys, time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CACHE, NOW, ROOT, UA, bar_end, jload, jsave, over_budget, start_date, yf_download

FULL_DAYS = {"1d": 730, "1h": 729}
BATCH = {"1d": 200, "1h": 100}
EARN_PER_RUN = int(os.environ.get("EARN_PER_RUN", "600"))
EARN_MAX_AGE = 7 * 86400


def sector_of(sic):
    """SEC SIC code -> SPDR sector ETF. A rough map: an industry code is not a GICS sector."""
    try:
        s = int(sic)
    except Exception:
        return None
    R = [((100, 999), "XLP"), ((1000, 1299), "XLB"), ((1300, 1399), "XLE"), ((1400, 1499), "XLB"), ((1500, 1799), "XLI"),
         ((2000, 2199), "XLP"), ((2200, 2399), "XLY"), ((2400, 2499), "XLB"), ((2500, 2599), "XLY"), ((2600, 2699), "XLB"),
         ((2700, 2799), "XLC"), ((2800, 2829), "XLB"), ((2830, 2839), "XLV"), ((2840, 2844), "XLP"), ((2845, 2899), "XLB"),
         ((2900, 2999), "XLE"), ((3000, 3399), "XLB"), ((3400, 3569), "XLI"), ((3570, 3579), "XLK"), ((3580, 3599), "XLI"),
         ((3630, 3639), "XLY"), ((3651, 3652), "XLY"), ((3600, 3699), "XLK"), ((3711, 3716), "XLY"), ((3751, 3751), "XLY"),
         ((3700, 3799), "XLI"), ((3812, 3812), "XLI"), ((3840, 3851), "XLV"), ((3873, 3873), "XLY"), ((3800, 3899), "XLK"),
         ((3900, 3999), "XLY"), ((4000, 4799), "XLI"), ((4800, 4899), "XLC"), ((4950, 4959), "XLI"), ((4900, 4999), "XLU"),
         ((5120, 5129), "XLV"), ((5140, 5149), "XLP"), ((5170, 5172), "XLE"), ((5000, 5199), "XLI"), ((5331, 5331), "XLP"),
         ((5400, 5499), "XLP"), ((5912, 5912), "XLP"), ((5200, 5999), "XLY"), ((6500, 6599), "XLRE"), ((6798, 6798), "XLRE"),
         ((6000, 6799), "XLF"), ((7310, 7319), "XLC"), ((7370, 7379), "XLK"), ((7800, 7899), "XLC"), ((7000, 7299), "XLY"),
         ((7500, 7599), "XLY"), ((7900, 7999), "XLY"), ((7300, 7399), "XLI"), ((8000, 8099), "XLV"), ((8731, 8731), "XLV"),
         ((8200, 8299), "XLY"), ((8100, 8999), "XLI")]
    for (a, b), etf in R:
        if a <= s <= b:
            return etf
    return None


def merge(old, new, tf):
    """Append new closed bars; returns (bars, split_suspected)."""
    new = [b[:5] for b in new if bar_end(b[0], tf) <= NOW]   # volume is not needed after the screen
    if not old:
        return new, False
    by_t = {b[0]: b for b in old}
    for b in new:
        o = by_t.get(b[0])
        if o and abs(o[4] - b[4]) / b[4] > 0.015:
            return old, True
    for b in new:
        by_t[b[0]] = b
    return sorted(by_t.values(), key=lambda b: b[0]), False


def update(tf, tickers, cache, path):
    bars = cache.setdefault("bars", {})
    for t in list(bars):
        if t not in tickers:
            del bars[t]
    full = [t for t in tickers if t not in bars]
    inc = [t for t in tickers if t in bars]
    resplit = []
    for k in range(0, len(inc), 400):
        b = inc[k:k + 400]
        d = yf_download(b, tf, period="10d" if tf == "1d" else "5d")
        for t in b:
            if t in d:
                bars[t], split = merge(bars[t], d[t], tf)
                if split:
                    resplit.append(t)
    full += resplit
    done = 0
    for k in range(0, len(full), BATCH[tf]):
        if over_budget(300):
            print(f"{tf}: time budget reached, {len(full) - done} full downloads left for the next run"); break
        b = full[k:k + BATCH[tf]]
        d = yf_download(b, tf, start=start_date(FULL_DAYS[tf]))
        for t in b:
            if t in d:
                bars[t], _ = merge(None, d[t], tf)
        done += len(b)
        jsave(path, cache)   # keep progress if the run is cut short
        time.sleep(1)
    cutoff = NOW - (FULL_DAYS[tf] + 5) * 86400
    for t in bars:
        bars[t] = [x[:5] for x in bars[t] if x[0] >= cutoff]
    cache["fetched"] = int(NOW)
    print(f"{tf}: {len(bars)} tickers cached ({len(inc)} updated, {done} full downloads, {len(resplit)} re-downloaded after a split)")


def sec_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def update_sectors(uni):
    path = os.path.join(CACHE, "sectors.json")
    sec = jload(path, {}) or {}
    stocks = [t for t, v in uni["tickers"].items() if not v["etf"] and t not in sec]
    if not stocks:
        return
    try:
        ct = sec_get("https://www.sec.gov/files/company_tickers.json")
    except Exception as e:
        print("sectors: SEC ticker list unavailable:", e); return
    cik = {v["ticker"].replace(".", "-"): v["cik_str"] for v in ct.values()}
    def one(t):
        c = cik.get(t)
        if not c:
            return t, {"sic": None, "etf": None}
        try:
            j = sec_get(f"https://data.sec.gov/submissions/CIK{int(c):010d}.json")
            return t, {"sic": j.get("sic"), "industry": j.get("sicDescription"), "etf": sector_of(j.get("sic"))}
        except Exception:
            return t, None
    n = 0
    with ThreadPoolExecutor(8) as ex:
        for k in range(0, len(stocks), 8):   # SEC asks for at most 10 requests a second
            if over_budget(240):
                break
            t0 = time.time()
            for t, v in ex.map(one, stocks[k:k + 8]):
                if v is not None:
                    sec[t] = v; n += 1
            time.sleep(max(0, 1.0 - (time.time() - t0)))
    jsave(path, sec)
    print(f"sectors: {n} looked up, {len(sec)} stored")


def earnings_dates(t):
    import yfinance as yf
    try:
        df = yf.Ticker(t).get_earnings_dates(limit=12)
        if df is None:
            return []
        return sorted(int(ix.timestamp()) for ix in df.index)
    except Exception:
        return None   # Yahoo answers the same way when it throttles and when it has no dates, so retry later


def update_earnings(uni):
    path = os.path.join(CACHE, "earnings.json")
    ear = jload(path, {}) or {}
    stocks = [t for t, v in uni["tickers"].items() if not v["etf"]]
    for t in list(ear):
        if t not in uni["tickers"]:
            del ear[t]
    due = sorted((t for t in stocks if NOW - ear.get(t, {}).get("checked", 0) > EARN_MAX_AGE),
                 key=lambda t: ear.get(t, {}).get("checked", 0))[:EARN_PER_RUN]
    if not due:
        return
    ok = fail = streak = 0
    for k in range(0, len(due), 20):
        if over_budget(200):
            break
        b = due[k:k + 20]
        with ThreadPoolExecutor(4) as ex:
            res = list(ex.map(earnings_dates, b))
        for t, d in zip(b, res):
            if d is None:
                fail += 1; streak += 1
                e = ear.setdefault(t, {"checked": 0, "dates": []})
                e["fails"] = e.get("fails", 0) + 1
                if e["fails"] >= 3:          # failed on three separate runs: treat as no dates for a week
                    e.update(checked=int(NOW), fails=0)
                continue
            streak = 0; ear[t] = {"checked": int(NOW), "dates": d}; ok += 1
        if streak >= 15:
            print("earnings: Yahoo is throttling; the rest waits for the next run"); break
        time.sleep(1)
    jsave(path, ear)
    print(f"earnings: {ok} refreshed, {fail} failed, {len(ear)} of {len(stocks)} stocks have dates")


def main():
    uni = jload(os.path.join(CACHE, "universe.json"))
    if not uni:
        print("no universe yet"); return
    real = jload(os.path.join(ROOT, "data", "trades_real.json"), {}) or {}
    real_t = sorted({t["ticker"].upper().replace(".", "-") for t in real.get("trades", []) if t.get("ticker")})
    daily_t = sorted(set(uni["tickers"]) | set(real_t))
    hourly_t = sorted(set(uni["hourly"]) | set(real_t))
    hp = os.path.join(CACHE, "hourly.json.gz"); dp = os.path.join(CACHE, "daily.json.gz")
    only = os.environ.get("ONLY_TF")
    if only != "1d":
        h = jload(hp, {}) or {}
        update("1h", hourly_t, h, hp); jsave(hp, h); del h
    if only != "1h":
        d = jload(dp, {}) or {}
        update("1d", daily_t, d, dp); jsave(dp, d)
    if os.environ.get("SKIP_EXTRAS") != "1":
        update_sectors(uni)
        update_earnings(uni)


if __name__ == "__main__":
    main()
