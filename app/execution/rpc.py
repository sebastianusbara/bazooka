from __future__ import annotations

import logging
import time
from typing import Any, Optional

import httpx

from ..models import SOL_MINT, TOKEN_2022_PROGRAM, TOKEN_PROGRAM

log = logging.getLogger("bazooka.rpc")


class Rpc:
    def __init__(self, url: str, timeout: float = 20.0):
        self.url = url
        self.timeout = timeout
        self._id = 0

    def call(self, method: str, params: list) -> Any:
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        resp = httpx.post(self.url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data and data["error"]:
            raise RuntimeError(f"RPC {method} error: {data['error']}")
        return data.get("result")

    # ---- queries ----
    def get_balance_lamports(self, pubkey: str) -> int:
        res = self.call("getBalance", [pubkey, {"commitment": "confirmed"}])
        return int((res or {}).get("value", 0))

    def get_sol_balance(self, pubkey: str) -> float:
        return self.get_balance_lamports(pubkey) / 1_000_000_000.0

    def get_token_balance_raw(self, owner: str, mint: str) -> tuple[int, int]:
        """(raw_amount, decimals) dari token account owner utk mint ini."""
        res = self.call(
            "getTokenAccountsByOwner",
            [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
        )
        total_raw = 0
        decimals = 0
        for acc in (res or {}).get("value", []):
            info = acc.get("account", {}).get("data", {}).get("parsed", {}).get("info", {})
            ta = info.get("tokenAmount", {})
            total_raw += int(ta.get("amount", "0"))
            decimals = int(ta.get("decimals", decimals))
        return total_raw, decimals

    def get_token_balances(self, owner: str) -> dict[str, tuple[int, int]]:
        """Semua token account non-zero milik owner: mint → (raw_amount, decimals).

        Dipakai rekonsiliasi saat start mode live. Token-2022 ikut dicek.
        """
        out: dict[str, tuple[int, int]] = {}
        for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            res = self.call(
                "getTokenAccountsByOwner",
                [owner, {"programId": program}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
            )
            for acc in (res or {}).get("value", []):
                info = acc.get("account", {}).get("data", {}).get("parsed", {}).get("info", {})
                mint = info.get("mint")
                if not mint:
                    continue
                ta = info.get("tokenAmount", {})
                raw = int(ta.get("amount", "0"))
                decimals = int(ta.get("decimals", 0))
                prev, _ = out.get(mint, (0, decimals))
                out[mint] = (prev + raw, decimals)
        return {m: v for m, v in out.items() if v[0] > 0}

    # ---- sending ----
    def send_transaction(self, signed_b64: str, max_retries: int = 3) -> str:
        params = [
            signed_b64,
            {"encoding": "base64", "skipPreflight": False, "preflightCommitment": "confirmed", "maxRetries": max_retries},
        ]
        sig = self.call("sendTransaction", params)
        return str(sig)

    def confirm(self, signature: str, timeout: float = 60.0, poll: float = 2.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                res = self.call("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
                value = (res or {}).get("value", [None])
                st = value[0] if value else None
                if st is not None:
                    if st.get("err"):
                        log.warning("tx %s failed: %s", signature, st["err"])
                        return False
                    if st.get("confirmationStatus") in ("confirmed", "finalized"):
                        return True
            except Exception as e:
                log.warning("confirm poll error: %s", e)
            time.sleep(poll)
        return False
