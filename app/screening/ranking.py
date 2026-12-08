"""Skor edge untuk `recommend`/`quick_scan`/`micro_scan` (advisory).

`score_token()` menjawab "apakah token ini lolos standar risiko Bazooka?".
Skor itu statis dan tidak cukup untuk memilih *entry* low-cap: token baru
sering seri di skor rendah karena umur/organic belum terbentuk, sementara
perbedaan peluang profit justru ada di flow, momentum, dan kedalaman
likuiditas.

Modul ini punya dua profil:

- `general` : kandidat likuid/bervolume, penekanan pada tradeability + safety.
- `micro`   : khusus $5k-$15k, penekanan pada flow/momentum, toleransi umur
              lebih muda tetapi penalti overhang/dev/LP lebih keras.

Komponen yang dipakai adalah hal yang secara mekanis mempengaruhi PnL:

- tradeability : slippage/fee/exit. Likuiditas tipis dan roundtrip loss
                 tinggi memakan profit sebelum harga bergerak.
- flow         : tekanan beli vs jual (buy pressure, volume imbalance,
                 net buyers, holder growth). Proxy demand jangka pendek.
- momentum     : posisi harga 5m/1h. Sweet spot = naik tapi belum parabola.
- safety       : konsentrasi top10, riwayat dev, dev balance, LP, organic.
- freshness    : umur token vs horizon hold.

Veto struktural (rugged, roundtrip tak terukur, authority aktif,
non-transferable/transfer-fee, likuiditas di bawah floor profil) membatasi
skor maksimum 15.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from ..config import RiskConfig
from ..models import TokenSnapshot, safe_float

_PROFILES: dict[str, dict] = {
    "general": {
        "weights": {
            "tradeability": 0.32,
            "flow": 0.24,
            "momentum": 0.16,
            "safety": 0.18,
            "freshness": 0.10,
        },
        "min_liq": 3000.0,
        "liq_lo": 3000.0,
        "liq_hi": 250_000.0,
        "ratio_target": 0.55,
        "rt_max": 10.0,
        "impact_max": 5.0,
        "hot_1h": 150.0,
        "hot_5m": 80.0,
        "top10_slope": 1.8,
        "top10_note": 30.0,
        "dev_slope": 2.0,
        "dev_cap": 60.0,
        "dev_note": 50,
        "organic_min_age": 10.0,
        "holders_min": 30,
        "rt_score_scale": 8.0,
        "impact_score_scale": 12.0,
        "freshness": "general",
        "hard_fail_penalty": 2.5,
    },
    "micro": {
        "weights": {
            "tradeability": 0.22,
            "flow": 0.32,
            "momentum": 0.20,
            "safety": 0.18,
            "freshness": 0.08,
        },
        "min_liq": 1000.0,
        "liq_lo": 1000.0,
        "liq_hi": 60_000.0,
        "ratio_target": 0.35,
        "rt_max": 8.0,
        "impact_max": 4.0,
        "hot_1h": 200.0,
        "hot_5m": 120.0,
        "top10_slope": 2.2,
        "top10_note": 35.0,
        "dev_slope": 3.0,
        "dev_cap": 70.0,
        "dev_note": 20,
        "organic_min_age": 20.0,
        "holders_min": 20,
        "rt_score_scale": 10.0,
        "impact_score_scale": 15.0,
        "freshness": "micro",
        "hard_fail_penalty": 1.5,
    },
}


@dataclass
class EdgeScore:
    score: float
    components: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    vetoes: list[str] = field(default_factory=list)
    profile: str = "general"

    @property
    def vetoed(self) -> bool:
        return bool(self.vetoes)


def _profile(name: str) -> dict:
    return _PROFILES.get((name or "").lower(), _PROFILES["general"])


def _clip(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _log_scale(v: float, lo: float, hi: float) -> float:
    if v <= lo:
        return 0.0
    if v >= hi:
        return 100.0
    return _clip((math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo)) * 100.0)


def _stat(snap: TokenSnapshot, window: str, key: str) -> Optional[float]:
    stats = {"5m": snap.stats_5m, "1h": snap.stats_1h}.get(window) or {}
    return safe_float(stats.get(key), None)


def _flow_component(snap: TokenSnapshot) -> tuple[float, list[str]]:
    """Proxy tekanan beli jangka pendek. 0-100 + catatan."""
    notes: list[str] = []
    buys = sells = None
    buy_vol = sell_vol = None
    net_buyers = traders = None
    for window in ("5m", "1h"):
        b = _stat(snap, window, "numBuys")
        s = _stat(snap, window, "numSells")
        if b is None and s is None:
            continue
        buys, sells = b or 0.0, s or 0.0
        buy_vol = _stat(snap, window, "buyVolume")
        sell_vol = _stat(snap, window, "sellVolume")
        net_buyers = _stat(snap, window, "numNetBuyers")
        traders = _stat(snap, window, "numTraders")
        if buys + sells >= 3 or window == "1h":
            break

    total = (buys or 0.0) + (sells or 0.0)
    if total < 3:
        return 45.0, ["flow tipis (<3 trade)"]

    pressure = _clip((buys or 0.0) / total * 100.0)
    if pressure < 40:
        notes.append(f"tekanan jual dominan ({pressure:.0f}% beli)")
    elif pressure > 60:
        notes.append(f"tekanan beli kuat ({pressure:.0f}% beli)")

    vol_total = (buy_vol or 0.0) + (sell_vol or 0.0)
    vol_pressure = _clip((buy_vol or 0.0) / vol_total * 100.0) if vol_total > 0 else 50.0
    if vol_total > 0 and vol_pressure > 65:
        notes.append(f"volume beli {vol_pressure:.0f}% (akumulasi)")

    if traders and traders > 0 and net_buyers is not None:
        net_share = _clip((net_buyers / traders) * 100.0)
    else:
        net_share = 50.0

    hg = _stat(snap, "1h", "holderChange")
    holder_growth = _clip(50.0 + (hg or 0.0) / 2.0)
    if hg is not None and hg > 20:
        notes.append(f"holder +{hg:.0f}% 1h")

    score = 0.40 * pressure + 0.30 * vol_pressure + 0.20 * net_share + 0.10 * holder_growth
    return _clip(score), notes


def _momentum_leg(chg: float, hot: float) -> float:
    """0-100 untuk satu horizon; di atas `hot` dianggap overheated."""
    if chg <= -40:
        return _clip(40.0 + chg)
    if chg < 0:
        return _clip(40.0 + chg * 0.5)
    if chg <= hot * 0.2:
        return 50.0 + chg / (hot * 0.2) * 20.0
    if chg <= hot:
        return 70.0 + (chg - hot * 0.2) / (hot * 0.8) * 30.0
    return _clip(100.0 - (chg - hot) / max(hot, 1.0) * 100.0)


def _momentum_component(snap: TokenSnapshot, prof: dict) -> tuple[float, list[str]]:
    notes: list[str] = []
    hot_1h = prof["hot_1h"]
    hot_5m = prof["hot_5m"]
    chg5 = _stat(snap, "5m", "priceChange")
    chg1h = _stat(snap, "1h", "priceChange")
    if chg5 is None and chg1h is None:
        return 50.0, ["momentum belum ada data"]

    m5 = _momentum_leg(chg5, hot_5m) if chg5 is not None else None
    m1 = _momentum_leg(chg1h, hot_1h) if chg1h is not None else None
    if m5 is not None and m1 is not None:
        score = 0.4 * m5 + 0.6 * m1
    else:
        score = m5 if m5 is not None else m1 or 50.0

    if chg1h is not None and chg1h > hot_1h:
        notes.append(f"harga +{chg1h:.0f}% 1h (overheated)")
    elif chg1h is not None and chg1h < -25:
        notes.append(f"harga {chg1h:.0f}% 1h (falling knife)")
    elif chg1h is not None and 5 <= chg1h <= hot_1h * 0.6:
        notes.append(f"momentum +{chg1h:.0f}% 1h (sweet spot)")
    if chg5 is not None and chg5 > hot_5m:
        notes.append(f"+{chg5:.0f}% dalam 5m (panas)")
    return _clip(score), notes


def _tradeability_component(
    snap: TokenSnapshot,
    risk: Optional[RiskConfig],
    prof: dict,
) -> tuple[float, list[str]]:
    notes: list[str] = []
    liq = snap.liquidity_usd or 0.0
    liq_score = _log_scale(liq, prof["liq_lo"], prof["liq_hi"])
    if liq < prof["min_liq"]:
        notes.append(f"likuiditas tipis ${liq:,.0f} (slippage/exit buruk)")

    mcap = snap.mcap_usd or 0.0
    ratio = (liq / mcap) if mcap > 0 else 0.0
    ratio_score = _clip(ratio / prof["ratio_target"] * 100.0)
    if mcap > 0 and ratio < prof["ratio_target"] * 0.4:
        notes.append(f"likuiditas cuma {ratio * 100:.0f}% mcap (pool tipis)")

    rt = snap.roundtrip_loss_pct
    if rt is None:
        rt_score = 15.0
    else:
        rt_score = _clip(100.0 - rt * prof["rt_score_scale"])
        if rt > prof["rt_max"]:
            notes.append(f"roundtrip loss {rt:.1f}% (fee/tax mahal)")
        elif rt > prof["rt_max"] * 0.5:
            notes.append(f"roundtrip loss {rt:.1f}% (cukup besar)")

    impact = snap.price_impact_pct
    impact_score = 100.0 if impact is None else _clip(100.0 - impact * prof["impact_score_scale"])
    if impact is not None and impact > prof["impact_max"]:
        notes.append(f"price impact {impact:.1f}%")

    if risk is not None and liq > 0 and risk.max_pool_share > 0:
        # posisi vs pool tidak bisa dihitung tanpa harga SOL; floor likuiditas
        # di atas sudah menangkap kasus paling berbahaya.
        pass

    score = 0.40 * liq_score + 0.20 * ratio_score + 0.25 * rt_score + 0.15 * impact_score
    return _clip(score), notes


def _safety_component(
    snap: TokenSnapshot,
    prof: dict,
) -> tuple[float, list[str], list[str]]:
    notes: list[str] = []
    vetoes: list[str] = []
    score = 100.0
    age = snap.age_minutes

    if snap.rugged:
        vetoes.append("rugged")
    if snap.mint_authority not in (None, "", "11111111111111111111111111111111"):
        vetoes.append("mint authority aktif")
    if snap.freeze_authority not in (None, "", "11111111111111111111111111111111"):
        vetoes.append("freeze authority aktif")
    if snap.non_transferable:
        vetoes.append("non-transferable")
    if snap.transfer_fee:
        vetoes.append("transfer fee aktif")

    if snap.top10_pct is not None:
        overhang = _clip((snap.top10_pct - 10.0) * prof["top10_slope"], 0.0, 70.0)
        score -= overhang
        if snap.top10_pct > prof["top10_note"]:
            notes.append(f"top10 {snap.top10_pct:.0f}% (overhang dump)")
        elif snap.top10_pct <= 20:
            notes.append(f"top10 {snap.top10_pct:.0f}% (cukup tersebar)")
    else:
        notes.append("top10 tidak diketahui")

    if snap.dev_mints is not None:
        score -= _clip(snap.dev_mints * prof["dev_slope"], 0.0, prof["dev_cap"])
        if snap.dev_mints > prof["dev_note"]:
            notes.append(f"dev sudah bikin {snap.dev_mints} token (spammer)")

    if snap.dev_balance_pct is not None:
        score -= _clip(snap.dev_balance_pct * 2.0, 0.0, 30.0)
        if snap.dev_balance_pct > 10:
            notes.append(f"dev masih pegang {snap.dev_balance_pct:.0f}% supply")

    if snap.holder_count is not None:
        if snap.holder_count < prof["holders_min"]:
            score -= 25.0
            notes.append(f"holder cuma {snap.holder_count} (distribusi belum ada)")
        elif snap.holder_count < 50:
            score -= 10.0

    if snap.lp_locked_pct is not None and snap.lp_locked_pct < 80:
        score -= (80.0 - snap.lp_locked_pct) * 0.5
        if snap.lp_locked_pct < 50:
            notes.append(f"LP locked {snap.lp_locked_pct:.0f}%")

    organic = snap.organic_score
    if organic is not None and organic < 20 and (age is None or age >= prof["organic_min_age"]):
        score -= (20.0 - organic) * 1.2
        if organic <= 0:
            notes.append("organic score 0 (bot-heavy)")

    liq_change = _stat(snap, "1h", "liquidityChange")
    if liq_change is not None and liq_change < -25:
        score -= 15.0
        notes.append(f"likuiditas turun {liq_change:.0f}% 1h (exit risk)")

    if getattr(snap, "mayhem_mode", False):
        score -= 15.0
        notes.append("mayhem mode")

    return _clip(score), notes, vetoes


def _freshness_component(age: Optional[float], kind: str) -> tuple[float, list[str]]:
    if age is None:
        return 40.0, ["umur tidak diketahui"]

    if kind == "micro":
        if age < 0.5:
            return 20.0, [f"umur {age:.1f}m (pre-discovery, noise)"]
        if age < 1:
            return 30.0, [f"umur {age:.1f}m (sangat baru)"]
        if age < 2:
            return 45.0, [f"umur {age:.0f}m (baru)"]
        if age < 5:
            return 65.0, []
        if age < 25:
            return 100.0, []
        if age < 45:
            return 90.0, []
        if age < 90:
            return 70.0, [f"umur {age:.0f}m (runway menipis)"]
        if age < 180:
            return 50.0, [f"umur {age / 60:.0f}j (terlambat)"]
        return 30.0, [f"umur {age / 60:.0f}j (terlambat)"]

    if age < 1:
        return 30.0, [f"umur {age:.0f}m (terlalu baru, noise)"]
    if age < 3:
        return 40.0 + (age - 1.0) / 2.0 * 15.0, [f"umur {age:.0f}m (sangat baru)"]
    if age < 30:
        return 55.0 + (age - 3.0) / 27.0 * 40.0, []
    if age < 60:
        return 95.0 - (age - 30.0) / 30.0 * 5.0, []
    if age < 180:
        return 90.0 - (age - 60.0) / 120.0 * 25.0, []
    if age < 360:
        return 65.0 - (age - 180.0) / 180.0 * 20.0, [f"umur {age / 60:.0f}j (runway pendek)"]
    return 35.0, [f"umur {age / 60:.0f}j (terlambat)"]


def edge_score(
    snap: TokenSnapshot,
    risk: Optional[RiskConfig] = None,
    max_roundtrip_loss_pct: Optional[float] = None,
    max_price_impact_pct: Optional[float] = None,
    hard_fail_count: int = 0,
    profile: str = "general",
) -> EdgeScore:
    """Hitung skor edge 0-100 untuk ranking scan.

    `hard_fail_count` = jumlah filter hard yang gagal. Tidak mem-veto, hanya
    penalti kecil, supaya kandidat yang belum lolos filter tetap bisa
    diperingkat saat tidak ada yang lolos.
    """
    prof = _profile(profile)
    rt_max = prof["rt_max"] if max_roundtrip_loss_pct is None else max_roundtrip_loss_pct
    impact_max = prof["impact_max"] if max_price_impact_pct is None else max_price_impact_pct

    trade, trade_notes = _tradeability_component(snap, risk, prof)
    flow, flow_notes = _flow_component(snap)
    momentum, mom_notes = _momentum_component(snap, prof)
    safety, safety_notes, vetoes = _safety_component(snap, prof)
    fresh, fresh_notes = _freshness_component(snap.age_minutes, prof["freshness"])

    if snap.roundtrip_loss_pct is None:
        vetoes.append("roundtrip tak terukur (honeypot risk)")
    elif snap.roundtrip_loss_pct > rt_max:
        vetoes.append(f"roundtrip loss {snap.roundtrip_loss_pct:.1f}% > {rt_max:.0f}%")
    if snap.price_impact_pct is not None and snap.price_impact_pct > impact_max:
        vetoes.append(f"price impact {snap.price_impact_pct:.1f}% > {impact_max:.0f}%")
    if (snap.liquidity_usd or 0.0) < prof["min_liq"]:
        vetoes.append(f"likuiditas < ${prof['min_liq']:,.0f}")

    comps = {
        "tradeability": round(trade, 2),
        "flow": round(flow, 2),
        "momentum": round(momentum, 2),
        "safety": round(safety, 2),
        "freshness": round(fresh, 2),
    }
    weights = prof["weights"]
    total = sum(comps[k] * weights[k] for k in weights)

    total -= min(15.0, max(0, hard_fail_count) * prof["hard_fail_penalty"])

    notes = []
    for _label, val, ns in (
        ("flow", flow, flow_notes),
        ("momentum", momentum, mom_notes),
        ("safety", safety, safety_notes),
        ("tradeability", trade, trade_notes),
        ("freshness", fresh, fresh_notes),
    ):
        notes.extend(ns)

    if vetoes:
        total = min(total, 15.0)
    return EdgeScore(
        score=round(_clip(total), 2),
        components=comps,
        notes=list(dict.fromkeys(notes))[:6],
        vetoes=list(dict.fromkeys(vetoes)),
        profile=prof["freshness"],
    )


# ---------------------------------------------------------------------------
# Pre-ranking murah (metadata discovery) sebelum snapshot/quote per token.
# ---------------------------------------------------------------------------

def candidate_pre_score(c, profile: str = "general") -> float:
    """Skor kasar dari metadata discovery, untuk memilih pool yang di-deep-eval.

    Tujuannya bukan menilai keamanan, hanya mengurutkan kandidat supaya
    request mahal (snapshot + 2 quote) dipakai ke token yang paling mungkin
    punya flow/likuiditas.
    """
    micro = (profile or "").lower() == "micro"
    raw = getattr(c, "raw", None) or {}
    liq = safe_float(getattr(c, "liquidity_usd", 0.0), 0.0) or 0.0
    holders = safe_float(raw.get("holderCount"), 0.0) or 0.0
    organic = safe_float(raw.get("organicScore"), 0.0) or 0.0
    mcap = safe_float(getattr(c, "mcap_usd", 0.0), 0.0) or 0.0

    s5 = raw.get("stats5m") or {}
    s1 = raw.get("stats1h") or {}
    stats = s5 if (safe_float(s5.get("numBuys"), 0) or 0) + (safe_float(s5.get("numSells"), 0) or 0) >= 3 else s1
    buys = safe_float(stats.get("numBuys"), 0.0) or 0.0
    sells = safe_float(stats.get("numSells"), 0.0) or 0.0
    total = buys + sells
    pressure = (buys / total * 100.0) if total > 0 else 50.0

    buy_vol = safe_float(stats.get("buyVolume"), 0.0) or 0.0
    sell_vol = safe_float(stats.get("sellVolume"), 0.0) or 0.0
    vol_total = buy_vol + sell_vol
    vol_pressure = (buy_vol / vol_total * 100.0) if vol_total > 0 else 50.0

    chg1h = safe_float(s1.get("priceChange"), None)
    chg5 = safe_float(s5.get("priceChange"), None)
    momentum = 50.0
    if chg1h is not None:
        momentum = _momentum_leg(chg1h, 200.0 if micro else 150.0)
    if chg5 is not None:
        momentum = 0.4 * _momentum_leg(chg5, 120.0 if micro else 80.0) + 0.6 * momentum

    audit = raw.get("audit") or {}
    top10 = safe_float(audit.get("topHoldersPercentage"), None)
    dev_mints = safe_float(audit.get("devMints"), None)

    if micro:
        score = (
            0.36 * _clip(pressure)
            + 0.10 * _clip(vol_pressure)
            + 0.22 * _log_scale(liq, 1000.0, 60_000.0)
            + 0.20 * _clip(momentum)
            + 0.06 * _log_scale(holders, 15.0, 1000.0)
            + 0.06 * _clip(organic)
        )
        # posisi dalam band 5k-15k: mcap 5-12k sedikit lebih menarik,
        # mendekati 15k kurang ruang gerak tetapi lebih aman.
        if mcap:
            if 5000 <= mcap <= 12000:
                score += 5.0
            elif mcap > 14000:
                score -= 5.0
    else:
        score = (
            0.32 * _log_scale(liq, 1500.0, 150_000.0)
            + 0.24 * _clip(pressure)
            + 0.12 * _clip(vol_pressure)
            + 0.12 * _log_scale(holders, 20.0, 2000.0)
            + 0.10 * _clip(organic)
            + 0.10 * _clip(momentum)
        )

    if top10 is not None and top10 > 45:
        score -= 25.0
    elif top10 is not None and top10 > 30:
        score -= 12.0
    if dev_mints is not None and dev_mints > 100:
        score -= 20.0
    elif dev_mints is not None and dev_mints > 50:
        score -= 8.0
    if liq < (1000 if micro else 2000):
        score -= 25.0
    if chg1h is not None and chg1h > (350 if micro else 300):
        score -= 15.0
    if chg1h is not None and chg1h < -40:
        score -= 15.0
    age = getattr(c, "age_minutes", None)
    if age is not None and age < 0.5:
        score -= 8.0
    if age is not None and age > 180:
        score -= 8.0
    return round(_clip(score), 2)
