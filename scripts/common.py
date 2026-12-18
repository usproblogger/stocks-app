"""Shared helpers: paths, cache files (gzipped JSON kept on the `data` branch), Yahoo downloads, market-hours clock."""
import gzip, json, math, os, time, warnings
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

warnings.filterwarnings("ignore")
ET = ZoneInfo("America/New_York")
CHI = ZoneInfo("America/Chicago")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
CACHE = os.path.join(OUT, "cache")
os.makedirs(CACHE, exist_ok=True)
NOW = time.time()
T0 = time.time()
BUDGET = float(os.environ.get("TIME_BUDGET", "0") or 0)   # seconds; 0 = no limit
UA = "stocks-app usproblogger@gmail.com"   # SEC wants "name email" and refuses URLs in the User-Agent


def over_budget(margin=0):
    return bool(BUDGET) and time.time() - T0 > BUDGET - min(margin, BUDGET * 0.25)


def jload(path, default=None):
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt") as f:
                return json.load(f)
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def jsave(path, obj):
    tmp = path
    if path.endswith(".gz"):
        with gzip.open(tmp, "wt", compresslevel=6) as f:
            json.dump(obj, f, separators=(",", ":"))
    else:
        with open(tmp, "w") as f:
            json.dump(obj, f, separators=(",", ":"))


def chi(ts):
    return datetime.fromtimestamp(ts, CHI).strftime("%Y-%m-%d %H:%M")


def session_close(ts):
    """16:00 ET on the calendar day (ET) of ts."""
    d = datetime.fromtimestamp(ts, ET)
    return int(d.replace(hour=16, minute=0, second=0, microsecond=0).timestamp())


def bar_end(t, tf):
    """End time of a regular-hours bar that starts at t."""
    if tf == "1d":
        return session_close(t)
    return min(t + 3600, session_close(t))


def _num(x):
    try:
        x = float(x)
        return None if math.isnan(x) else x
    except Exception:
        return None


def yf_download(tickers, tf, start=None, period=None):
    """Returns {ticker: [[t, o, h, l, c, v], ...]} with t = bar start (Unix s). Regular hours only, split-adjusted."""
    import yfinance as yf
    import logging
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    kw = dict(interval="1h" if tf == "1h" else "1d", group_by="ticker", threads=True, progress=False,
              auto_adjust=False, prepost=False, actions=False)
    if start:
        kw["start"] = start
    else:
        kw["period"] = period or "10d"
    out = {}
    for attempt in range(2):
        try:
            df = yf.download(list(tickers), **kw)
            break
        except Exception as e:
            print("download error", e); time.sleep(5); df = None
    if df is None or df.empty:
        return out
    multi = hasattr(df.columns, "levels") and df.columns.nlevels == 2
    for tk in tickers:
        try:
            sub = df[tk] if multi else df
        except KeyError:
            continue
        rows = []
        try:
            arr = sub[["Open", "High", "Low", "Close", "Volume"]].to_numpy()
        except KeyError:
            continue
        for idx, r in zip(sub.index, arr):
            o, h, l, c, v = (_num(x) for x in r)
            if None in (o, h, l, c) or c <= 0:
                continue
            ts = idx.to_pydatetime()
            if tf == "1d":
                ts = datetime(ts.year, ts.month, ts.day, tzinfo=ET)
            rows.append([int(ts.timestamp()), round(o, 4), round(h, 4), round(l, 4), round(c, 4), int(v or 0)])
        if rows:
            out[tk] = rows
    return out


def start_date(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
