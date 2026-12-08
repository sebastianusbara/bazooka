from __future__ import annotations

from ..config import FilterConfig
from ..models import (
    FilterResult,
    TokenSnapshot,
    TOKEN_2022_PROGRAM,
    is_mayhem,
    launchpad_excluded,
    text_value,
)


def apply_filters(snap: TokenSnapshot, cfg: FilterConfig, roundtrip_loss_pct=None) -> list[FilterResult]:
    """Filter HARD. Token lolos hanya kalau SEMUA filter hard lulus."""
    out: list[FilterResult] = []

    def add(name: str, passed: bool, reason: str, severity: str = "hard"):
        out.append(FilterResult(name=name, passed=passed, reason=reason, severity=severity))

    # daftar blocklist
    add("not_blocked", snap.mint not in cfg.blocked_mints, "mint di blocklist" if snap.mint in cfg.blocked_mints else "ok")

    # launchpad whitelist (kosong = semua)
    if cfg.allowed_launchpads:
        lp = text_value(snap.launchpad).lower()
        ok = any(a.lower() in lp for a in cfg.allowed_launchpads)
        add("launchpad_allowed", ok, f"launchpad={snap.launchpad!r}" if not ok else "ok")

    # launchpad exclusion (mis. Dynamic BC / Meteora DBC)
    excl = getattr(cfg, "excluded_launchpads", []) or []
    excluded = launchpad_excluded(snap.launchpad, excl)
    add("launchpad_not_excluded", not excluded, f"launchpad={snap.launchpad!r} dikecualikan" if excluded else "ok")

    # authority
    if cfg.require_mint_revoked:
        passed = snap.mint_authority in (None, "", "11111111111111111111111111111111")
        add("mint_authority_revoked", passed, "mint authority masih aktif" if not passed else "ok")
        if snap.mint_authority is None and cfg.reject_unknown and not snap.sources:
            add("mint_authority_known", False, "authority tidak terverifikasi (tidak ada sumber data)")

    if cfg.require_freeze_revoked:
        passed = snap.freeze_authority in (None, "", "11111111111111111111111111111111")
        add("freeze_authority_revoked", passed, "freeze authority masih aktif" if not passed else "ok")

    # pump.fun Mayhem Mode (extra 1b agent, artificial volume, not organic)
    mayhem = is_mayhem(snap)
    add("not_mayhem_mode", not mayhem, "pump.fun Mayhem Mode" if mayhem else "ok")

    # not rugged
    add("not_rugged", not snap.rugged, "token terflag rugged" if snap.rugged else "ok")

    # token-2022 risks
    if snap.token_program == TOKEN_2022_PROGRAM:
        if cfg.reject_token_2022_transfer_fee:
            add("no_transfer_fee", not snap.transfer_fee, "Token-2022 transfer fee aktif" if snap.transfer_fee else "ok")
        if cfg.reject_permanent_delegate:
            add("no_permanent_delegate", snap.permanent_delegate in (None, ""), "permanent delegate aktif" if snap.permanent_delegate not in (None, "") else "ok")
        if cfg.reject_non_transferable:
            add("transferable", not snap.non_transferable, "non-transferable" if snap.non_transferable else "ok")

    # LP locked
    if snap.lp_locked_pct is not None:
        max_unlocked = cfg.max_lp_unlocked_pct
        locked_ok = snap.lp_locked_pct >= (100.0 - max_unlocked)
        add("lp_locked", locked_ok, f"LP locked {snap.lp_locked_pct:.1f}%" if not locked_ok else "ok", severity="soft")

    # market cap minimum
    min_mcap = getattr(cfg, "min_mcap_usd", 0.0) or 0.0
    if min_mcap > 0:
        if snap.mcap_usd is None or snap.mcap_usd <= 0:
            add("min_mcap", not cfg.reject_unknown, "market cap tidak diketahui")
        else:
            add("min_mcap", snap.mcap_usd >= min_mcap, f"mcap ${snap.mcap_usd:,.0f} < ${min_mcap:,.0f}" if snap.mcap_usd < min_mcap else "ok")

    # likuiditas
    liq_ok = snap.liquidity_usd >= cfg.min_liquidity_usd
    add("min_liquidity", liq_ok, f"likuiditas ${snap.liquidity_usd:,.0f} < ${cfg.min_liquidity_usd:,.0f}" if not liq_ok else "ok")

    # umur (min_age_minutes <= 0 = filter umur dimatikan)
    if cfg.min_age_minutes > 0:
        age = snap.age_minutes
        if age is None:
            add("min_age", not cfg.reject_unknown, "umur token tidak diketahui")
        else:
            add("min_age", age >= cfg.min_age_minutes, f"umur {age:.0f}m < {cfg.min_age_minutes:.0f}m" if age < cfg.min_age_minutes else "ok")

    # holder concentration
    if snap.top10_pct is None:
        add("top10_concentration", not cfg.reject_unknown, "data konsentrasi tidak tersedia")
    else:
        add("top10_concentration", snap.top10_pct <= cfg.max_top10_pct, f"top10 {snap.top10_pct:.1f}% > {cfg.max_top10_pct:.1f}%" if snap.top10_pct > cfg.max_top10_pct else "ok")

    # jumlah holder
    if snap.holder_count is not None:
        add("min_holders", snap.holder_count >= cfg.min_holders, f"holders {snap.holder_count} < {cfg.min_holders}" if snap.holder_count < cfg.min_holders else "ok")

    # riwayat dev (serial spammer); max_dev_mints <= 0 = filter dimatikan
    if cfg.max_dev_mints > 0 and snap.dev_mints is not None:
        add("dev_history", snap.dev_mints <= cfg.max_dev_mints, f"dev sudah bikin {snap.dev_mints} token (> {cfg.max_dev_mints})" if snap.dev_mints > cfg.max_dev_mints else "ok", severity="hard")

    # organic score
    if snap.organic_score is None:
        add("organic_score", not cfg.reject_unknown, "organic score tidak tersedia", severity="soft")
    else:
        add("organic_score", snap.organic_score >= cfg.min_organic_score, f"organic {snap.organic_score:.0f} < {cfg.min_organic_score:.0f}" if snap.organic_score < cfg.min_organic_score else "ok")

    # price impact
    if snap.price_impact_pct is not None:
        add("price_impact", snap.price_impact_pct <= cfg.max_price_impact_pct, f"price impact {snap.price_impact_pct:.2f}% > {cfg.max_price_impact_pct:.1f}%" if snap.price_impact_pct > cfg.max_price_impact_pct else "ok")

    # roundtrip / honeypot
    if roundtrip_loss_pct is None:
        add("roundtrip_sellable", False, "tidak bisa simulasi jual balik (honeypot risk)")
    else:
        add("roundtrip_sellable", roundtrip_loss_pct <= cfg.max_roundtrip_loss_pct, f"roundtrip loss {roundtrip_loss_pct:.1f}% > {cfg.max_roundtrip_loss_pct:.1f}%" if roundtrip_loss_pct > cfg.max_roundtrip_loss_pct else "ok")

    return out


def hard_failed(filters: list[FilterResult]) -> list[FilterResult]:
    return [f for f in filters if not f.passed and f.severity == "hard"]
