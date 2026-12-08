from __future__ import annotations

from typing import Optional

from ..config import AppConfig, RiskConfig
from ..models import Position, TokenSnapshot


def kelly_lite(risk: RiskConfig, wallet_sol: float) -> float:
    """Ukuran posisi dasar dalam SOL (sebelum cap pool)."""
    size = min(risk.max_trade_sol, wallet_sol * risk.risk_pct_of_wallet)
    return max(0.0, size)


def position_size_sol(
    snap: TokenSnapshot,
    risk: RiskConfig,
    wallet_sol: float,
    sol_price_usd: float,
) -> float:
    """Hitung ukuran posisi SOL dengan cap likuiditas & sisa cash."""
    size = kelly_lite(risk, wallet_sol)

    # cap by pool share: posisi (USD) <= max_pool_share * likuiditas
    if sol_price_usd > 0:
        max_usd_by_pool = snap.liquidity_usd * risk.max_pool_share
        max_sol_by_pool = max_usd_by_pool / sol_price_usd
        size = min(size, max_sol_by_pool)

    # jangan pakai semua cash
    size = min(size, max(0.0, wallet_sol * 0.5))

    if size < risk.min_trade_sol:
        return 0.0
    return round(size, 6)


def daily_loss_ok(realized_pnl_today_usd: float, equity_usd: float, limit_pct: float) -> bool:
    if equity_usd <= 0:
        return False
    loss_pct = -min(0.0, realized_pnl_today_usd) / equity_usd * 100.0
    return loss_pct < limit_pct


# reason exit yang memicu cooldown mint (bukan exit karena profit)
COOLDOWN_REASONS = ("stop_loss", "time_stop", "liquidity_drop", "stale_price")


def can_open_new(
    open_count: int,
    entries_today: int,
    consecutive_losses: int,
    risk: RiskConfig,
) -> tuple[bool, str]:
    """Gate entry: kapasitas, kuota harian, dan loss beruntun.

    Ambang 0 di config berarti "tidak dibatasi", jadi config lama tetap jalan
    seperti sebelumnya. Return (boleh_beli, alasan_ditolak).
    """
    if open_count >= risk.max_open_positions:
        return False, f"max open positions ({risk.max_open_positions})"
    if risk.max_entries_per_day > 0 and entries_today >= risk.max_entries_per_day:
        return False, f"kuota entry harian ({risk.max_entries_per_day}) habis"
    if risk.max_consecutive_losses > 0 and consecutive_losses >= risk.max_consecutive_losses:
        return False, f"{consecutive_losses}x loss beruntun (limit {risk.max_consecutive_losses})"
    return True, ""


# ---------- exit logic (dipakai engine untuk posisi terbuka) ----------

def check_exit(pos: Position, price_now: float, liquidity_now: Optional[float], risk: RiskConfig) -> list[tuple[str, float]]:
    """Kembalikan daftar (reason, fraction_to_sell) yang perlu dijual."""
    if pos.entry_price_usd <= 0 or price_now <= 0:
        return []
    actions: list[tuple[str, float]] = []
    pnl_pct = (price_now / pos.entry_price_usd - 1.0) * 100.0

    # update high water (caller persist)
    # stop loss
    if pnl_pct <= -risk.stop_loss_pct:
        actions.append(("stop_loss", 1.0))
        return actions

    # invalidation: likuiditas turun
    if liquidity_now is not None and pos.entry_liquidity_usd > 0:
        liq_drop = (1.0 - liquidity_now / pos.entry_liquidity_usd) * 100.0
        if liq_drop >= risk.liquidity_drop_pct:
            actions.append(("liquidity_drop", 1.0))
            return actions

    # time stop: keluar kalau sudah lewat batas waktu DAN belum menunjukkan profit.
    # Winner di atas time_stop_min_profit_pct dibiarkan jalan (biar ekor kanan tidak terpotong).
    age_min = 0.0
    if pos.opened_at is not None:
        from ..models import utcnow
        age_min = (utcnow() - pos.opened_at).total_seconds() / 60.0
    if age_min >= risk.max_hold_minutes and not pos.tp1_done:
        if pnl_pct < risk.time_stop_min_profit_pct:
            actions.append(("time_stop", 1.0))
            return actions

    # take profit berlapis
    if not pos.tp1_done and pnl_pct >= risk.tp1_pct:
        actions.append(("tp1", risk.tp1_fraction))
    if pos.tp1_done and not pos.tp2_done and pnl_pct >= risk.tp2_pct:
        actions.append(("tp2", risk.tp2_fraction))

    # trailing stop (dari high water)
    high = max(pos.high_water_usd, price_now)
    if high > 0:
        drop_from_high = (1.0 - price_now / high) * 100.0
        # trailing aktif setelah TP1 atau profit positif
        if (pos.tp1_done or pnl_pct > 0) and drop_from_high >= risk.trailing_pct:
            # kalau sudah ada TP action, trailing jual sisanya
            actions.append(("trailing_stop", 1.0))

    return actions
