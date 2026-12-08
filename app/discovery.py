from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Optional

from .config import AppConfig
from .data import dexscreener, geckoterminal, jupiter
from .data.snapshot import _lp_locked_pct  # reuse
from .models import SOL_MINT, is_pumpfun, launchpad_excluded, safe_float, safe_int, text_value

log = logging.getLogger("bazooka.discovery")

# dex yang menandakan token sudah "bonded"/graduated ke AMM penuh (bukan bonding curve pump.fun)
BONDED_DEXES = {"pumpswap", "raydium", "raydium-clmm", "meteora", "orca", "lifinity", "phoenix", "openbook"}
NON_BONDED_DEXES = {"pumpfun", "pump.fun", "bonk", ""}  # bonding curve / launchpad awal

DEFAULT_EXCLUDED_LAUNCHPADS = [
    "dynamic bc", "dynamic-bc", "dynamic_bc", "dynamicbc",
    "dynamic bonding curve", "dynamic-bonding-curve",
    "meteora-dbc", "meteora dbc", "meteora-dynamic-bonding-curve", "dbc",
]


@dataclass
class Candidate:
    mint: str
    symbol: str
    name: str
    source: str
    mcap_usd: float
    liquidity_usd: float
    age_minutes: Optional[float]
    launchpad: str
    dex_id: str
    bonded: bool
    total_supply: Optional[float] = None
    mayhem_mode: bool = False
    url: str = ""
    notes: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BondedStatus:
    bonded: bool
    reason: str
    dex_id: str = ""
    migrated_pair: Optional[str] = None
    lp_locked_pct: Optional[float] = None


def is_bonded(mint: str, cfg: Optional[AppConfig] = None) -> BondedStatus:
    """Deteksi apakah token sudah 'bonded'/graduated ke AMM penuh.

    Definisi yang dipakai (pragmatik):
      - pair utama (likuiditas terbesar) ada di DEX AMM (pumpswap/raydium/meteora/orca...)
        bukan `pumpfun` bonding curve; DAN
      - LP sudah locked/burned (lpLockedPct tinggi) bila data ada; DAN
      - token punya pool AMM terpisah.
    Kalau data tidak cukup → bonded=False (jangan asumsi).
    """
    pairs = dexscreener.token_pairs(mint)
    if not pairs:
        return BondedStatus(False, "tidak ada pair")

    # pumpfun-only?
    dexes = {(p.get("dexId") or "").lower() for p in pairs}
    has_bonded_dex = any(d in BONDED_DEXES for d in dexes)
    only_curve = bool(dexes) and dexes.issubset(NON_BONDED_DEXES)

    if only_curve or not has_bonded_dex:
        return BondedStatus(False, f"hanya bonding curve / dex={sorted(dexes)}", dex_id=sorted(dexes)[0] if dexes else "")

    # pilih pair AMM bonded dgn likuiditas terbesar
    amm_pairs = [p for p in pairs if (p.get("dexId") or "").lower() in BONDED_DEXES]
    best = max(amm_pairs, key=lambda p: safe_float((p.get("liquidity") or {}).get("usd"), 0.0) or 0.0)

    lp_locked = _lp_locked_pct(_rugcheck_report(mint)) if cfg is not None else None
    pair_addr = best.get("pairAddress")

    # syarat LP locked kalau ada data; kalau tidak ada data, anggap bonded karena AMM ada
    lp_ok = True if lp_locked is None else lp_locked >= 50.0
    bonded = has_bonded_dex and not only_curve and lp_ok
    reason = f"AMM dex={best.get('dexId')}" + ("" if lp_ok else f" LP locked {lp_locked}%")
    return BondedStatus(bonded, reason, dex_id=(best.get("dexId") or "").lower(), migrated_pair=pair_addr, lp_locked_pct=lp_locked)


def _rugcheck_report(mint: str) -> dict:
    try:
        from .data.rugcheck import report
        return report(mint) or {}
    except Exception:
        return {}


# ----------------------------- discovery -----------------------------

def discover_lowcap(
    cfg: Optional[AppConfig] = None,
    min_mcap: float = 5000.0,
    max_mcap: float = 15000.0,
    limit: int = 30,
    sources=("jupiter", "dexscreener"),
    include_bonded: bool = False,
    require_known_mcap: bool = True,
    excluded_launchpads=None,
    pumpfun_only: bool = False,
) -> list[Candidate]:
    """Cari token potensial low-cap (mcap min_mcap..max_mcap USD).

    Ini HANYA lapisan discovery + ranking kasar. Token yang lolos TIDAK
    otomatis aman; Bazooka tetap menjalankan hard risk filter, scoring,
    anti-honeypot, dan (opsional) LLM veto sebelum beli.
    """
    found: dict[str, Candidate] = {}
    if excluded_launchpads is None:
        excluded_launchpads = DEFAULT_EXCLUDED_LAUNCHPADS

    if "jupiter" in sources:
        for c in _from_jupiter(cfg, min_mcap, max_mcap, limit * 3, require_known_mcap):
            found.setdefault(c.mint, c)
    # kategori Jupiter: pool lebih besar dari /recent (yang dibatasi ~30 item).
    # "trending" = toptrending, "traded" = toptraded, "organic" = toporganicscore.
    for src, cat in (("trending", "toptrending"), ("traded", "toptraded"), ("organic", "toporganicscore")):
        if src in sources:
            for c in _from_jupiter_category(cfg, cat, "5m", min_mcap, max_mcap, 100, require_known_mcap):
                found.setdefault(c.mint, c)
    # GeckoTerminal new_pools: sumber utama micro-cap $5k-$15k.
    if "geckoterminal" in sources or "gt" in sources:
        for c in _from_geckoterminal(cfg, min_mcap, max_mcap, limit, require_known_mcap):
            found.setdefault(c.mint, c)
    if "dexscreener" in sources:
        for c in _from_dexscreener(cfg, min_mcap, max_mcap, limit * 3, require_known_mcap):
            found.setdefault(c.mint, c)
    # gmgn dipisah; GMGN memblok 403 tanpa browser/API key. Lihat catatan skill.
    if "gmgn" in sources:
        for c in _from_gmgn(cfg, min_mcap, max_mcap, limit * 3):
            found.setdefault(c.mint, c)

    out: list[Candidate] = []
    for c in found.values():
        if not include_bonded and c.bonded:
            continue
        if launchpad_excluded(c.launchpad or c.dex_id, list(excluded_launchpads or [])):
            continue
        if pumpfun_only and not (is_pumpfun(c.launchpad) or is_pumpfun(c.dex_id)):
            continue
        if c.mayhem_mode or (c.total_supply is not None and is_pumpfun(c.launchpad or c.dex_id) and c.total_supply >= 1_500_000_000):
            continue
        out.append(c)
    # urutkan: tidak-bonded dulu, lalu likuiditas turun
    out.sort(key=lambda c: (c.bonded, -c.liquidity_usd))
    return out[:limit]


def _from_jupiter(cfg, min_mcap, max_mcap, n, require_known_mcap) -> list[Candidate]:
    res: list[Candidate] = []
    items = jupiter.recent(n, cfg) or []
    for t in items:
        c = _candidate_from_jupiter(t, "jupiter", min_mcap, max_mcap, require_known_mcap)
        if c is not None:
            res.append(c)
    return res


def _from_jupiter_category(cfg, category, interval, min_mcap, max_mcap, n, require_known_mcap) -> list[Candidate]:
    res: list[Candidate] = []
    items = jupiter.category(category, interval, cfg) or []
    for t in items[:n]:
        c = _candidate_from_jupiter(t, category.replace("top", ""), min_mcap, max_mcap, require_known_mcap)
        if c is not None:
            res.append(c)
    return res


def _candidate_from_jupiter(t, source, min_mcap, max_mcap, require_known_mcap) -> Optional[Candidate]:
    mint = t.get("id")
    if not mint or mint == SOL_MINT:
        return None
    mcap = safe_float(t.get("mcap"), None) or safe_float(t.get("fdv"), None)
    if require_known_mcap and mcap is None:
        return None
    if mcap is not None and not (min_mcap <= mcap <= max_mcap):
        return None
    dex_id = text_value(t.get("launchpad")).lower()
    notes = []
    audit = t.get("audit") or {}
    if audit.get("devMints", 0) and audit["devMints"] > 10:
        notes.append(f"dev serial spammer ({audit['devMints']} token)")
    if (t.get("organicScore") or 0) < 20:
        notes.append("organic score rendah")
    created = t.get("createdAt")
    age = _age_min(created)
    return Candidate(
        mint=mint, symbol=t.get("symbol") or "", name=t.get("name") or "",
        source=source, mcap_usd=mcap or 0.0, liquidity_usd=safe_float(t.get("liquidity"), 0.0) or 0.0,
        age_minutes=age, launchpad=text_value(t.get("launchpad")), dex_id=dex_id,
        bonded=False, total_supply=safe_float(t.get("totalSupply"), None),
        mayhem_mode=_mayhem_from_item(t), url=f"https://gmgn.ai/sol/token/{mint}", notes=notes, raw=t,
    )


def _gt_window_stats(a: dict, window: str) -> dict:
    tx = (a.get("transactions") or {}).get(window) or {}
    buys = safe_int(tx.get("buys"), None)
    sells = safe_int(tx.get("sells"), None)
    pc = safe_float((a.get("price_change_percentage") or {}).get(window), None)
    vol = safe_float((a.get("volume_usd") or {}).get(window), None)
    out = {
        "numBuys": buys,
        "numSells": sells,
        "numTraders": safe_int(tx.get("unique_traders"), None),
        "priceChange": pc,
    }
    if vol is not None and (buys is not None or sells is not None):
        total = (buys or 0) + (sells or 0)
        share = (buys or 0) / total if total > 0 else 0.5
        out["buyVolume"] = vol * share
        out["sellVolume"] = vol * (1.0 - share)
    return out


def _from_geckoterminal(cfg, min_mcap, max_mcap, limit, require_known_mcap) -> list[Candidate]:
    """Pool Solana baru dari GeckoTerminal (discovery micro-cap)."""
    res: list[Candidate] = []
    for p in geckoterminal.new_pools(pages=5, cfg=cfg):
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id") or ""
        mint = base_id.split("_", 1)[1] if base_id.startswith("solana_") else ""
        if not mint or mint == SOL_MINT:
            continue
        mcap = safe_float(a.get("market_cap_usd"), None) or safe_float(a.get("fdv_usd"), None)
        if require_known_mcap and not mcap:
            continue
        if mcap is not None and not (min_mcap <= mcap <= max_mcap):
            continue
        dex_id = ((rel.get("dex") or {}).get("data") or {}).get("id") or ""
        label = text_value(a.get("name"))
        symbol = label.split(" / ")[0].strip() if label else ""
        age = _age_min(a.get("pool_created_at"))
        stats_5m = _gt_window_stats(a, "m5")
        stats_1h = _gt_window_stats(a, "h1")
        res.append(Candidate(
            mint=mint, symbol=symbol, name=symbol, source="geckoterminal",
            mcap_usd=mcap or 0.0,
            liquidity_usd=safe_float(a.get("reserve_in_usd"), 0.0) or 0.0,
            age_minutes=age, launchpad=dex_id, dex_id=dex_id,
            bonded=dex_id in BONDED_DEXES,
            url=f"https://www.geckoterminal.com/solana/pools/{a.get('address') or ''}",
            raw={
                "holderCount": None,
                "organicScore": 0,
                "audit": {},
                "stats5m": stats_5m,
                "stats1h": stats_1h,
                "geckoterminal": True,
            },
        ))
        if len(res) >= limit:
            break
    return res


def _from_dexscreener(cfg, min_mcap, max_mcap, n, require_known_mcap) -> list[Candidate]:    # pakai profile terbaru lalu enrich per-token; defensif.
    res: list[Candidate] = []
    try:
        from .http import get_json
        profiles = get_json("https://api.dexscreener.com/token-profiles/latest/v1", timeout=15) or []
    except Exception as e:
        log.warning("dexscreener profiles error: %s", e)
        return res
    for p in profiles:
        if p.get("chainId") != "solana":
            continue
        mint = p.get("tokenAddress")
        if not mint or mint == SOL_MINT:
            continue
        pair = dexscreener.best_pair(mint)
        if not pair:
            continue
        mcap = safe_float(pair.get("marketCap"), None) or safe_float(pair.get("fdv"), None)
        if require_known_mcap and mcap is None:
            continue
        if mcap is not None and not (min_mcap <= mcap <= max_mcap):
            continue
        dex_id = (pair.get("dexId") or "").lower()
        base = pair.get("baseToken") or {}
        res.append(Candidate(
            mint=mint, symbol=base.get("symbol") or "", name=base.get("name") or "",
            source="dexscreener", mcap_usd=mcap or 0.0,
            liquidity_usd=safe_float((pair.get("liquidity") or {}).get("usd"), 0.0) or 0.0,
            age_minutes=None, launchpad=dex_id, dex_id=dex_id,
            bonded=dex_id in BONDED_DEXES, url=pair.get("url") or f"https://dexscreener.com/solana/{mint}",
            raw=pair,
        ))
        if len(res) >= n:
            break
    return res


def _from_gmgn(cfg, min_mcap, max_mcap, n) -> list[Candidate]:
    """GMGN adapter (opsional, TIDAK terverifikasi).

    GMGN memblok request HTTP biasa (403 Cloudflare). Tidak ada API publik yang
    dijamin. Gunakan salah satu:
      - OpenCode `browser` skill untuk membaca halaman GMGN, atau
      - GMGN API key resmi kalau punya, isi header/env (lihat README skill).
    Tanpa konfigurasi, kembalikan kosong (tidak memecahkan pipeline).
    """
    key = None
    try:
        import os
        key = os.environ.get("GMGN_API_KEY")
    except Exception:
        key = None
    if not key:
        log.info("gmgn source diminta tapi GMGN_API_KEY tidak ada → dilewati (GMGN 403 tanpa browser).")
        return []
    # TODO: isi endpoint resmi GMGN di sini setelah konfirmasi dokumen; defensif.
    return []


def _mayhem_from_item(t: dict) -> bool:
    if any(t.get(k) is True for k in ("mayhem", "is_mayhem", "mayhem_mode", "isMayhem", "mayhemMode")):
        return True
    tags = t.get("tags") or []
    if isinstance(tags, list) and any(str(x).lower() in ("mayhem", "mayhem-mode", "mayhem_mode") for x in tags):
        return True
    ts = safe_float(t.get("totalSupply"), None)
    lp = text_value(t.get("launchpad")).lower()
    return bool(ts and ts >= 1_500_000_000 and "pump" in lp)


def _age_min(created) -> Optional[float]:
    from .models import parse_ts, utcnow
    ts = parse_ts(created)
    if ts is None:
        return None
    return max(0.0, (utcnow() - ts).total_seconds() / 60.0)
