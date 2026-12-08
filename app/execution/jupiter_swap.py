from __future__ import annotations

import logging
from typing import Optional

from ..config import AppConfig
from ..data import jupiter
from ..models import SOL_MINT, TradeResult
from .rpc import Rpc
from .wallet import load_keypair, sign_versioned_transaction

log = logging.getLogger("bazooka.swap")


class JupiterSwap:
    """Eksekusi swap nyata via Jupiter (mainnet)."""

    def __init__(self, cfg: AppConfig):
        if not cfg.private_key:
            raise ValueError("private key belum diset (BAZOOKA_PRIVATE_KEY)")
        self.cfg = cfg
        self.keypair = load_keypair(cfg.private_key)
        self.pubkey = str(self.keypair.pubkey())
        self.rpc = Rpc(cfg.rpc_url)

    # ------------------------------------------------------------------
    def swap(
        self,
        input_mint: str,
        output_mint: str,
        amount_raw: int,
        slippage_bps: Optional[int] = None,
    ) -> TradeResult:
        slip = slippage_bps if slippage_bps is not None else self.cfg.risk.slippage_bps
        amount_raw = int(amount_raw)
        if amount_raw <= 0:
            return TradeResult(False, error="amount_raw <= 0", input_mint=input_mint, output_mint=output_mint)

        quote_resp = jupiter.quote(input_mint, output_mint, amount_raw, slip, cfg=self.cfg)
        if not quote_resp:
            return TradeResult(False, error="gagal mendapat quote Jupiter", input_mint=input_mint, output_mint=output_mint)

        built = jupiter.build_swap(
            quote_resp, self.pubkey, slippage_bps=slip,
            max_priority_fee_lamports=self.cfg.risk.max_priority_fee_lamports, cfg=self.cfg,
        )
        if not built or not built.get("swapTransaction"):
            return TradeResult(False, error="gagal build swap transaction", input_mint=input_mint, output_mint=output_mint)

        try:
            signed_b64 = sign_versioned_transaction(built["swapTransaction"], self.keypair)
            signature = self.rpc.send_transaction(signed_b64)
        except Exception as e:
            log.exception("send tx error")
            return TradeResult(False, error=f"send error: {e}", input_mint=input_mint, output_mint=output_mint)

        ok = self.rpc.confirm(signature, timeout=60.0)
        if not ok:
            return TradeResult(False, signature=signature, error="transaksi tidak terkonfirmasi / gagal",
                               input_mint=input_mint, output_mint=output_mint)

        try:
            amount_out = int(quote_resp.get("outAmount", "0"))
        except Exception:
            amount_out = 0

        return TradeResult(
            success=True, signature=signature, input_mint=input_mint, output_mint=output_mint,
            amount_in_raw=amount_raw, amount_out_raw=amount_out,
        )

    # ------------------------------------------------------------------
    def buy_with_sol(self, mint: str, sol_amount: float, slippage_bps: Optional[int] = None) -> TradeResult:
        lamports = int(sol_amount * 1_000_000_000)
        return self.swap(SOL_MINT, mint, lamports, slippage_bps)

    def sell_for_sol(self, mint: str, token_amount_raw: int, slippage_bps: Optional[int] = None) -> TradeResult:
        return self.swap(mint, SOL_MINT, int(token_amount_raw), slippage_bps)

    # ------------------------------------------------------------------
    def sol_balance(self) -> float:
        return self.rpc.get_sol_balance(self.pubkey)

    def token_balance_raw(self, mint: str) -> tuple[int, int]:
        return self.rpc.get_token_balance_raw(self.pubkey, mint)

    def token_balances(self) -> dict[str, tuple[int, int]]:
        """Semua token di wallet (untuk rekonsiliasi start live)."""
        return self.rpc.get_token_balances(self.pubkey)
