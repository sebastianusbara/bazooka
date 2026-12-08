from __future__ import annotations

import math

from ..config import ScoreConfig
from ..models import Score, TokenSnapshot, safe_float


def _clip(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _log_scale(v: float, lo: float, hi: float) -> float:
    """map log10 ke 0..100 di antara lo..hi."""
    if v <= lo:
        return 0.0
    if v >= hi:
        return 100.0
    return _clip((math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo)) * 100.0)


def score_token(snap: TokenSnapshot, cfg: ScoreConfig) -> Score:
    comps: dict[str, float] = {}
    notes: list[str] = []

    # likuiditas (log scale $5k..$1M)
    comps["liquidity"] = _log_scale(snap.liquidity_usd, 5_000, 1_000_000)

    # organic score
    comps["organic"] = _clip(safe_float(snap.organic_score, 0.0) or 0.0)

    # holders (log scale 50..5000)
    holders = snap.holder_count or 0
    comps["holders"] = _log_scale(float(holders), 50, 5000)

    # holder growth 1h (holderChange %), 0..100 -> clip 100 di 200%
    holder_change_1h = snap.stat("1h", "holderChange", 0.0)
    comps["holder_growth"] = _clip(holder_change_1h / 2.0) if holder_change_1h > 0 else 0.0

    # buy pressure 1h
    num_buys = snap.stat("1h", "numBuys", 0.0)
    num_sells = snap.stat("1h", "numSells", 0.0)
    total_tx = num_buys + num_sells
    bp = (num_buys / total_tx * 100.0) if total_tx > 0 else 50.0
    comps["buy_pressure"] = _clip(bp)
    if num_buys > num_sells * 1.3 and num_buys > 5:
        notes.append("buy pressure kuat 1h")

    # momentum 1h: sweet spot 10..150%; terlalu panas dikurangi
    chg1h = snap.stat("1h", "priceChange", 0.0)
    if chg1h <= 0:
        comps["momentum"] = _clip(50.0 + chg1h)  # turun → rendah
    elif chg1h <= 150:
        comps["momentum"] = _clip(50.0 + chg1h / 150.0 * 50.0)
    else:
        comps["momentum"] = _clip(100.0 - (chg1h - 150.0) / 5.0)  # overheated penalty
        notes.append(f"harga +{chg1h:.0f}% 1h (overheated)")

    # safety
    safety = 100.0
    if snap.top10_pct is not None:
        safety -= _clip((snap.top10_pct - 10.0), 0, 60)  # konsentrasi tinggi kurangi
    if snap.dev_mints is not None:
        safety -= _clip(snap.dev_mints * 2.0, 0, 60)
    if snap.transfer_fee:
        safety -= 30
    if snap.rugged:
        safety = 0
    if snap.mint_authority not in (None, "", "11111111111111111111111111111111"):
        safety = min(safety, 20)
    comps["safety"] = _clip(safety)

    # age: <30m rendah, 30m..1h naik, >=1h penuh
    age = snap.age_minutes
    if age is None:
        comps["age"] = 20.0
    elif age < 30:
        comps["age"] = age / 30.0 * 50.0
    elif age < 60:
        comps["age"] = 50.0 + (age - 30.0) / 30.0 * 50.0
    else:
        comps["age"] = 100.0

    # weighted total
    weights = cfg.weights or {}
    total_w = sum(weights.get(k, 1.0) for k in comps) or 1.0
    total = sum(comps[k] * weights.get(k, 1.0) for k in comps) / total_w

    return Score(total=round(total, 2), components={k: round(v, 2) for k, v in comps.items()}, notes=notes)
