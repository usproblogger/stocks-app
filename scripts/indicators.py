"""Indicator helpers shared with forex-app (scripts/strategies.py there): ATR, simple moving average, RSI."""

def atr_series(c, n=14):
    out = [None] * len(c); trs = []
    for i in range(1, len(c)):
        trs.append(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]), abs(c[i]["l"] - c[i - 1]["c"])))
        if len(trs) >= n:
            out[i] = sum(trs[-n:]) / n
    return out

def sma_series(v, n):
    out = [None] * len(v); s = 0.0
    for i, x in enumerate(v):
        s += x
        if i >= n: s -= v[i - n]
        if i >= n - 1: out[i] = s / n
    return out

def rsi_series(v, n=14):
    out = [None] * len(v)
    if len(v) <= n: return out
    g = l = 0.0
    for i in range(1, n + 1):
        ch = v[i] - v[i - 1]; g += max(ch, 0); l += max(-ch, 0)
    ag, al = g / n, l / n
    out[n] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(v)):
        ch = v[i] - v[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n; al = (al * (n - 1) + max(-ch, 0)) / n
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out
