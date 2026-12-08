from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import AppConfig
from .data import dexscreener, jupiter
from .discovery import is_bonded
from .data.snapshot import build_snapshot, check_roundtrip
from .models import Position, SOL_MINT, TokenSnapshot, safe_float
from .risk.portfolio import check_exit, daily_loss_ok, position_size_sol
from .screening.evaluate import evaluate_snapshot
from .storage.db import DB

log = logging.getLogger("bazooka.engine")


def _price_of(prices: dict, mint: str) -> float:
    entry = prices.get(mint) or {}
    return safe_float(entry.get("usdPrice"), 0.0) or 0.0


class Engine:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.mode = "live" if cfg.live_armed() else "paper"
        self.db = DB(cfg.db_full_path())
        self.executor = None
        if self.mode == "live":
            from .execution.jupiter_swap import JupiterSwap

            self.executor = JupiterSwap(cfg)

        # paper cash
        if self.db.get_state("paper_cash_sol") is None:
            self.db.set_state("paper_cash_sol", str(cfg.paper_start_sol))

        # cegah double trade dalam satu proses
        self._seen_this_loop: set[str] = set()

    # ------------------------------------------------------------------
    def kill_switch_active(self) -> bool:
        return self.cfg.kill_switch_path().exists()

    def sol_price_usd(self) -> float:
        return jupiter.get_price(SOL_MINT, self.cfg) or 0.0

    def wallet_sol(self) -> float:
        if self.mode == "live" and self.executor is not None:
            try:
                return self.executor.sol_balance()
            except Exception as e:
                log.warning("gagal baca saldo wallet: %s", e)
                return 0.0
        return float(self.db.get_state("paper_cash_sol", str(self.cfg.paper_start_sol)) or 0.0)

    # ------------------------------------------------------------------
    def discover(self) -> list[str]:
        """Kumpulkan kandidat mint: watchlist + token baru Jupiter."""
        seen: set[str] = set()
        out: list[str] = []

        def push(mint: Optional[str]):
            if mint and mint not in seen and mint != SOL_MINT:
                seen.add(mint)
                out.append(mint)

        for m in self.cfg.watchlist:
            push(m.strip())

        if self.cfg.discovery_recent_limit > 0:
            cap = self.cfg.max_candidates_per_loop + len(self.cfg.watchlist)
            for t in jupiter.recent(self.cfg.discovery_recent_limit, self.cfg):
                if len(out) >= cap:
                    break
                # prefilter sangat ringan; hard filter lengkap dilakukan nanti
                if (t.get("liquidity") or 0.0) < 100.0:
                    continue
                push(t.get("id"))

        return out[: self.cfg.max_candidates_per_loop + len(self.cfg.watchlist)]

    # ------------------------------------------------------------------
    def evaluate_mint(self, mint: str, use_llm: bool = True):
        # probe price-impact dilakukan oleh quote beli di check_roundtrip
        # (request yang sama), supaya tidak ada quote beli duplikat.
        snap = build_snapshot(mint, self.cfg, probe=False)
        roundtrip = check_roundtrip(mint, self.cfg, snap)
        decision = evaluate_snapshot(
            snap, self.cfg.filters, self.cfg.score, self.cfg.llm,
            roundtrip_loss_pct=roundtrip, use_llm=use_llm,
        )
        return decision

    # ------------------------------------------------------------------
    def run_once(self, use_llm: bool = True) -> dict:
        summary = {"scanned": 0, "bought": 0, "sold": 0, "kill_switch": False}
        if self.kill_switch_active():
            log.warning("KILL SWITCH aktif (%s) → tidak ada aksi.", self.cfg.kill_switch_path())
            summary["kill_switch"] = True
            return summary

        # 1) satu request harga untuk SOL + semua posisi terbuka
        open_positions = self.db.open_positions(self.mode)
        price_mints = [SOL_MINT] + [p.mint for p in open_positions]
        prices = jupiter.get_prices(price_mints, self.cfg)
        sol_price = _price_of(prices, SOL_MINT)

        # 2) kelola posisi terbuka dulu
        summary["sold"] += self.refresh_positions(sol_price=sol_price, prices=prices)

        # 3) daily loss limit
        equity_usd = self.wallet_sol() * sol_price + self._open_value_usd(sol_price, prices=prices)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        realized_today = self.db.realized_pnl_today(self.mode, today)
        if not daily_loss_ok(realized_today, equity_usd, self.cfg.risk.daily_loss_limit_pct):
            log.warning("DAILY LOSS LIMIT kena (realized=%.2f, equity=%.2f) → pause beli.", realized_today, equity_usd)
            return summary

        # 4) capacity
        open_count = len(self.db.open_positions(self.mode))
        if open_count >= self.cfg.risk.max_open_positions:
            log.info("max open positions (%d) tercapai → skip beli.", open_count)
            return summary

        # 5) discovery + evaluasi
        for mint in self.discover():
            if self.kill_switch_active():
                break
            if mint in self._seen_this_loop:
                continue
            self._seen_this_loop.add(mint)
            if self.db.has_open(self.mode, mint):
                continue
            try:
                decision = self.evaluate_mint(mint, use_llm=use_llm)
            except Exception as e:
                log.warning("evaluasi %s gagal: %s", mint, e)
                continue
            self.db.record_decision(decision)
            summary["scanned"] += 1

            log.info("[%s] %s score=%.0f %s", decision.action, decision.symbol or mint, decision.score,
                     " | ".join(decision.reasons[:3]))

            if decision.action != "BUY":
                continue

            if len(self.db.open_positions(self.mode)) >= self.cfg.risk.max_open_positions:
                break

            if self._open_position(decision.snapshot, sol_price):
                summary["bought"] += 1

            if len(self.db.open_positions(self.mode)) >= self.cfg.risk.max_open_positions:
                break

        self._seen_this_loop.clear()
        return summary

    def run_forever(self):
        log.info("Bazooka jalan mode=%s. Kill switch: bikin file %s untuk stop.", self.mode, self.cfg.kill_switch_path())
        try:
            while not self.kill_switch_active():
                try:
                    s = self.run_once()
                    log.info("loop: %s", s)
                except Exception as e:
                    log.exception("error di loop: %s", e)
                time.sleep(self.cfg.loop_seconds)
        except KeyboardInterrupt:
            log.info("dihentikan (Ctrl-C).")
        finally:
            self.db.close()

    # ------------------------------------------------------------------
    def _open_value_usd(self, sol_price: float, prices: dict | None = None) -> float:
        positions = self.db.open_positions(self.mode)
        if not positions:
            return 0.0
        if prices is None:
            prices = jupiter.get_prices([p.mint for p in positions], self.cfg)
        total = 0.0
        for p in positions:
            price = _price_of(prices, p.mint) or p.entry_price_usd
            total += p.qty * price
        return total

    def _open_position(self, snap: TokenSnapshot, sol_price: float) -> bool:
        if sol_price <= 0 or snap.price_usd <= 0:
            return False
        wallet = self.wallet_sol()
        size_sol = position_size_sol(snap, self.cfg.risk, wallet, sol_price)
        if size_sol <= 0:
            log.info("size 0 (wallet=%.4f sol, liq=%.0f) → skip %s", wallet, snap.liquidity_usd, snap.symbol)
            return False

        cost_usd = size_sol * sol_price
        fee_pct = self.cfg.paper_fee_pct / 100.0

        if self.mode == "live":
            assert self.executor is not None
            res = self.executor.buy_with_sol(snap.mint, size_sol, self.cfg.risk.slippage_bps)
            if not res.success:
                log.warning("LIVE buy gagal %s: %s", snap.symbol, res.error)
                return False
            decimals = snap.decimals
            qty = res.amount_out_raw / (10 ** decimals) if decimals is not None else 0.0
            if qty <= 0:
                qty = cost_usd / snap.price_usd
            entry_price = cost_usd / qty if qty > 0 else snap.price_usd
            tx_sig = res.signature
        else:
            # paper
            slip = self.cfg.risk.slippage_bps / 10000.0
            entry_price = snap.price_usd * (1.0 + slip)
            fee_usd = cost_usd * fee_pct
            qty = (cost_usd - fee_usd) / entry_price
            paper_cash = self.wallet_sol() - size_sol
            self.db.set_state("paper_cash_sol", str(max(0.0, paper_cash)))
            tx_sig = None

        pos = Position(
            mint=snap.mint, symbol=snap.symbol, mode=self.mode,
            entry_price_usd=entry_price, qty=qty, orig_qty=qty, decimals=snap.decimals,
            cost_usd=cost_usd, cost_sol=size_sol, opened_at=datetime.now(timezone.utc),
            high_water_usd=entry_price, entry_liquidity_usd=snap.liquidity_usd,
            pnl_usd=0.0,
        )
        pos.id = self.db.insert_position(pos)
        self.db.record_trade(self.mode, snap.mint, snap.symbol, "BUY", entry_price, qty, cost_usd, size_sol,
                             fee_usd=(cost_usd * fee_pct) if self.mode == "paper" else 0.0,
                             tx_signature=tx_sig, reason="open")
        log.info("BUY %s size=%.4f SOL @ $%.8f qty=%.2f mode=%s", snap.symbol, size_sol, entry_price, qty, self.mode)
        return True

    # ------------------------------------------------------------------
    def refresh_positions(self, sol_price: float | None = None, prices: dict | None = None) -> int:
        sold = 0
        positions = self.db.open_positions(self.mode)
        if not positions:
            return 0
        if prices is None:
            prices = jupiter.get_prices([p.mint for p in positions], self.cfg)
        if sol_price is None:
            sol_price = _price_of(prices, SOL_MINT) or self.sol_price_usd()
        risk = self.cfg.risk

        for pos in positions:
            price = _price_of(prices, pos.mint)
            if price <= 0:
                continue

            # update high water
            pos.high_water_usd = max(pos.high_water_usd, price)

            # exit khusus: jual sisa saat token bonded/graduated ke AMM
            if risk.sell_on_bonded and is_bonded(pos.mint, self.cfg).bonded:
                self._sell(pos, price, sol_price, 1.0, "bonded")
                sold += 1
                if pos.status == "open":
                    self.db.update_position(pos)
                continue

            liquidity_now = None
            pair = dexscreener.best_pair(pos.mint)
            if pair:
                liquidity_now = (pair.get("liquidity") or {}).get("usd")

            actions = check_exit(pos, price, liquidity_now, risk)
            # tp1/tp2 + trailing kadang bareng; proses urut, hindari double
            full = any(a[1] >= 1.0 for a in actions)

            for reason, fraction in actions:
                if fraction >= 1.0 or full:
                    frac = 1.0
                else:
                    frac = fraction
                # kalau trailing muncul bareng tp, jual sisa
                if reason == "trailing_stop":
                    frac = 1.0
                self._sell(pos, price, sol_price, frac, reason)
                sold += 1
                if reason == "tp1":
                    pos.tp1_done = True
                if reason == "tp2":
                    pos.tp2_done = True
                if frac >= 1.0 or pos.qty <= 1e-12:
                    break

            if pos.status == "open":
                self.db.update_position(pos)

        return sold

    def _sell(self, pos: Position, price: float, sol_price: float, fraction: float, reason: str):
        fraction = max(0.0, min(1.0, fraction))
        qty_sell = pos.qty * fraction
        if qty_sell <= 0:
            return

        proceeds_usd = qty_sell * price
        cost_removed = pos.cost_usd * fraction
        cost_sol_removed = pos.cost_sol * fraction
        fee_pct = self.cfg.paper_fee_pct / 100.0

        if self.mode == "live":
            assert self.executor is not None
            raw = int(qty_sell * (10 ** pos.decimals))
            res = self.executor.sell_for_sol(pos.mint, raw, self.cfg.risk.slippage_bps)
            if not res.success:
                log.warning("LIVE sell gagal %s: %s", pos.symbol, res.error)
                return
            # pakai harga saat ini sbg estimasi proceeds; konfirmasi on-chain saldo dilakukan operator
            tx_sig = res.signature
        else:
            proceeds_sol = proceeds_usd / sol_price if sol_price > 0 else 0.0
            fee_usd = proceeds_usd * fee_pct
            proceeds_usd_net = proceeds_usd - fee_usd
            cash = self.wallet_sol() + proceeds_sol * (1.0 - fee_pct)
            self.db.set_state("paper_cash_sol", str(max(0.0, cash)))
            proceeds_usd = proceeds_usd_net
            tx_sig = None

        realized_piece = proceeds_usd - cost_removed
        pos.pnl_usd = (pos.pnl_usd or 0.0) + realized_piece
        pos.qty -= qty_sell
        pos.cost_usd -= cost_removed
        pos.cost_sol -= cost_sol_removed

        self.db.record_trade(self.mode, pos.mint, pos.symbol, "SELL", price, qty_sell, proceeds_usd,
                             proceeds_usd / sol_price if sol_price > 0 else 0.0,
                             tx_signature=tx_sig, reason=reason)

        log.info("SELL %s %.0f%% reason=%s pnl_piece=$%.2f", pos.symbol, fraction * 100, reason, realized_piece)

        if pos.qty <= 1e-12 or fraction >= 1.0:
            self.db.close_position(pos, price, pos.pnl_usd or 0.0, reason)
            pos.status = "closed"
