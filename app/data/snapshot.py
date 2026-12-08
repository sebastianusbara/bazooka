from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

from ..config import AppConfig
from ..models import (
    SOL_MINT,
    TOKEN_2022_PROGRAM,
    TOKEN_PROGRAM,
    TokenSnapshot,
    parse_ts,
    safe_float,
    safe_int,
    text_value,
)
from . import dexscreener, helius, jupiter, rugcheck

log = logging.getLogger("bazooka.snapshot")

# Sumber metadata independen; ambil paralel supaya latency ~max(), bukan sum().
_metadata_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bazooka-meta")


def _future_result(fut: Future) -> dict:
    try:
        value = fut.result()
        return value if isinstance(value, dict) else {}
    except Exception as e:
        log.warning("snapshot metadata error: %s", e)
        return {}


def _merge_stats(primary: Optional[dict], fallback: Optional[dict]) -> dict:
    p = primary or {}
    f = fallback or {}
    if p:
        return p
    return f


def build_snapshot(mint: str, cfg: Optional[AppConfig] = None, probe: bool = True) -> TokenSnapshot:
    """Gabungkan data Jupiter + DexScreener + RugCheck jadi satu snapshot."""
    # Tiga sumber ini independen → jalankan bersamaan.
    jf = _metadata_pool.submit(jupiter.search, mint, cfg)
    df = _metadata_pool.submit(dexscreener.best_pair, mint)
    rf = _metadata_pool.submit(rugcheck.report, mint)
    j = _future_result(jf)
    ds = _future_result(df)
    rc = _future_result(rf)

    ds_liq = safe_float((ds.get("liquidity") or {}).get("usd"), None)
    base_token = ds.get("baseToken") or {}

    rc_token = rc.get("token") or {}
    rc_ext = rc.get("token_extensions") or {}
    rc_audit_j = j.get("audit") or {}

    # token-2022 transfer fee
    transfer_fee_cfg = rc_ext.get("transferFeeConfig")
    rc_transfer_fee = rc.get("transferFee") or {}
    transfer_fee = bool(transfer_fee_cfg) or (safe_float(rc_transfer_fee.get("pct"), 0.0) or 0.0) > 0

    # authority
    mint_authority = rc.get("mintAuthority", rc_token.get("mintAuthority"))
    freeze_authority = rc.get("freezeAuthority", rc_token.get("freezeAuthority"))
    # jupiter fallback
    if mint_authority is None and rc_audit_j.get("mintAuthorityDisabled") is True:
        mint_authority = None
    if freeze_authority is None and rc_audit_j.get("freezeAuthorityDisabled") is True:
        freeze_authority = None

    token_program = (
        j.get("tokenProgram")
        or rc.get("tokenProgram")
        or TOKEN_PROGRAM
    )

    # likuiditas
    liquidity_usd = (
        safe_float(j.get("liquidity"), None)
        or ds_liq
        or safe_float(rc.get("totalMarketLiquidity"), None)
        or 0.0
    )

    # holder concentration: prefer Jupiter (sudah exclude pool)
    top10_pct = safe_float(rc_audit_j.get("topHoldersPercentage"), None)
    if top10_pct is None:
        top10_pct = _top10_from_rugcheck(rc)

    # LP locked
    lp_locked_pct = _lp_locked_pct(rc)

    created_at = (
        parse_ts(j.get("createdAt"))
        or parse_ts(ds.get("pairCreatedAt"))
        or parse_ts(rc.get("detectedAt"))
    )

    price_usd = (
        safe_float(j.get("usdPrice"), None)
        or safe_float(ds.get("priceUsd"), None)
        or 0.0
    )

    snap = TokenSnapshot(
        mint=mint,
        name=j.get("name") or base_token.get("name") or rc_token.get("name") or "",
        symbol=j.get("symbol") or base_token.get("symbol") or rc_token.get("symbol") or "",
        decimals=safe_int(j.get("decimals"), safe_int(rc_token.get("decimals"), 6)) or 6,
        created_at=created_at,
        price_usd=price_usd,
        liquidity_usd=float(liquidity_usd),
        fdv_usd=_first_float(j.get("fdv"), ds.get("fdv"), 0.0) or 0.0,
        mcap_usd=_first_float(j.get("mcap"), ds.get("marketCap"), j.get("fdv"), ds.get("fdv"), 0.0) or 0.0,
        holder_count=safe_int(j.get("holderCount"), safe_int(rc.get("totalHolders"), None)),
        top10_pct=top10_pct,
        mint_authority=mint_authority,
        freeze_authority=freeze_authority,
        token_program=token_program,
        transfer_fee=transfer_fee,
        permanent_delegate=rc_ext.get("permanentDelegate"),
        non_transferable=bool(rc_ext.get("nonTransferable")),
        rugged=bool(rc.get("rugged")),
        lp_locked_pct=lp_locked_pct,
        dev_wallet=j.get("dev") or rc.get("creator"),
        dev_mints=safe_int(rc_audit_j.get("devMints"), None),
        dev_migrations=safe_int(rc_audit_j.get("devMigrations"), None),
        dev_balance_pct=safe_float(rc_audit_j.get("devBalancePercentage"),
                                   safe_float((j.get("audit") or {}).get("devBalancePercentage"), None)),
        launchpad=(
            text_value(j.get("launchpad"))
            or text_value(rc.get("launchpad"))
            or text_value(ds.get("dexId"))
        ),
        organic_score=safe_float(j.get("organicScore"), None),
        organic_label=j.get("organicScoreLabel") or "",
        total_supply=_first_float(j.get("totalSupply"), rc.get("totalSupply"), rc_token.get("supply")),
        circ_supply=_first_float(j.get("circSupply"), rc.get("circSupply"), rc_token.get("circulatingSupply")),
        mayhem_mode=bool(_find_mayhem_flag(j, rc)),
        stats_5m=_merge_stats(j.get("stats5m"), None),
        stats_1h=_merge_stats(j.get("stats1h"), None),
        stats_24h=_merge_stats(j.get("stats24h"), None),
        sources=[s for s, ok in (("jupiter", bool(j)), ("dexscreener", bool(ds)), ("rugcheck", bool(rc))) if ok],
    )

    # probe quote untuk price impact + (nanti) roundtrip
    if probe and cfg is not None:
        _apply_probe(snap, cfg)

    # verifikasi on-chain tambahan via Helius (kalau ada API key)
    if cfg is not None and cfg.helius_api_key:
        _apply_helius(snap, cfg)

    return snap


def _first_float(*vals):
    for v in vals:
        f = safe_float(v, None)
        if f is not None:
            return f
    return None


def _find_mayhem_flag(j: dict, rc: dict) -> bool:
    for src in (j, rc, (rc.get("token_extensions") or {}), (rc.get("audit") or {})):
        for key in ("mayhem", "is_mayhem", "mayhem_mode", "isMayhem", "mayhemMode", "mintMayhem", "mayhem_agent"):
            if isinstance(src, dict) and src.get(key) is True:
                return True
        tags = src.get("tags") if isinstance(src, dict) else None
        if isinstance(tags, list) and any(str(t).lower() in ("mayhem", "mayhem-mode", "mayhem_mode") for t in tags):
            return True
    return False


def _apply_helius(snap: TokenSnapshot, cfg: AppConfig) -> None:
    hv = helius.verify_onchain(snap.mint, cfg.helius_api_key or "")
    if not hv:
        return
    # hanya tambah sinyal berbahaya; jangan menurunkan ketat yang sudah terdeteksi
    if hv.get("mint_authority"):
        snap.mint_authority = hv["mint_authority"]
    if hv.get("freeze_authority"):
        snap.freeze_authority = hv["freeze_authority"]
    if not snap.name and hv.get("name"):
        snap.name = hv["name"]
    if not snap.symbol and hv.get("symbol"):
        snap.symbol = hv["symbol"]
    if "helius" not in snap.sources:
        snap.sources.append("helius")


def _apply_probe(snap: TokenSnapshot, cfg: AppConfig) -> None:
    probe_lamports = int(cfg.probe_sol * 1_000_000_000)
    q = jupiter.quote(SOL_MINT, snap.mint, probe_lamports, cfg.risk.slippage_bps, cfg=cfg)
    if q:
        snap.price_impact_pct = safe_float(q.get("priceImpactPct"), None)


def _top10_from_rugcheck(rc: dict) -> Optional[float]:
    holders = rc.get("topHolders") or []
    if not holders:
        return None
    known = rc.get("knownAccounts") or {}
    pool_owners = {k for k, v in known.items() if "pool" in str(v).lower() or "market" in str(v).lower()}
    pcts = []
    for h in holders:
        owner = h.get("owner") or h.get("address")
        if owner in pool_owners:
            continue
        p = safe_float(h.get("pct"), None)
        if p is not None:
            pcts.append(p)
    if not pcts:
        return None
    return round(sum(sorted(pcts, reverse=True)[:10]), 4)


def _lp_locked_pct(rc: dict) -> Optional[float]:
    markets = rc.get("markets") or []
    best = None
    for m in markets:
        lp = m.get("lp") or {}
        v = safe_float(lp.get("lpLockedPct", m.get("lpLockedPct")), None)
        if v is not None:
            best = v if best is None else max(best, v)
    return best


def check_roundtrip(mint: str, cfg: AppConfig, snap: TokenSnapshot) -> Optional[float]:
    """Simulasi beli kecil lalu jual balik → % kerugian roundtrip.

    Bukan bukti 100% honeypot, tapi menangkap fee/tax/route jual buruk.
    Kembalikan None kalau tidak bisa diukur (→ diperlakukan gagal di filter).
    """
    probe_lamports = int(cfg.probe_sol * 1_000_000_000)
    buy = jupiter.quote(SOL_MINT, mint, probe_lamports, cfg.risk.slippage_bps, cfg=cfg)
    if not buy:
        return None
    # Quote beli ini identik dengan probe price-impact; pakai ulang, jangan quote dua kali.
    price_impact = safe_float(buy.get("priceImpactPct"), None)
    if price_impact is not None:
        snap.price_impact_pct = price_impact
    out_raw = safe_int(buy.get("outAmount"), 0) or 0
    if out_raw <= 0:
        return None
    sell = jupiter.quote(mint, SOL_MINT, out_raw, cfg.risk.slippage_bps, cfg=cfg)
    if not sell:
        return None
    got = safe_int(sell.get("outAmount"), 0) or 0
    if probe_lamports <= 0:
        return None
    loss_pct = max(0.0, (1.0 - got / probe_lamports) * 100.0)
    return round(loss_pct, 4)
