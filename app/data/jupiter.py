from __future__ import annotations

import logging
from typing import Any, Optional

from ..config import AppConfig
from ..http import get_json, post_json
from ..models import SOL_MINT, USDC_MINT

log = logging.getLogger("bazooka.jupiter")

__all__ = [
    "SOL_MINT",
    "USDC_MINT",
    "get_price",
    "get_prices",
    "search",
    "recent",
    "category",
    "quote",
    "build_swap",
]


def _base(cfg: Optional[AppConfig]) -> str:
    return (cfg.jupiter_base if cfg else "https://lite-api.jup.ag").rstrip("/")


def _headers(cfg: Optional[AppConfig]) -> dict:
    key = cfg.jupiter_api_key if cfg else None
    return {"x-api-key": key} if key else {}


def get_price(mint: str, cfg: Optional[AppConfig] = None) -> Optional[float]:
    data = get_prices([mint], cfg)
    entry = data.get(mint)
    if not entry:
        return None
    return entry.get("usdPrice")


def get_prices(mints: list[str], cfg: Optional[AppConfig] = None) -> dict[str, dict]:
    if not mints:
        return {}
    try:
        data = get_json(
            f"{_base(cfg)}/price/v3",
            params={"ids": ",".join(mints)},
            headers=_headers(cfg),
            timeout=15,
        )
        return data if isinstance(data, dict) else {}
    except Exception as e:
        log.warning("jupiter price error: %s", e)
        return {}


def search(query: str, cfg: Optional[AppConfig] = None) -> Optional[dict]:
    """Cari token by mint atau simbol. Kembalikan objek token pertama."""
    try:
        data = get_json(
            f"{_base(cfg)}/tokens/v2/search",
            params={"query": query},
            headers=_headers(cfg),
            timeout=15,
        )
        if isinstance(data, list) and data:
            return data[0]
    except Exception as e:
        log.warning("jupiter search error: %s", e)
    return None


def recent(limit: int = 50, cfg: Optional[AppConfig] = None) -> list[dict]:
    """Token yang baru listing (discovery)."""
    try:
        data = get_json(f"{_base(cfg)}/tokens/v2/recent", headers=_headers(cfg), timeout=20)
        items = data if isinstance(data, list) else []
        return items[:limit]
    except Exception as e:
        log.warning("jupiter recent error: %s", e)
        return []


def category(category: str, interval: str = "5m", cfg: Optional[AppConfig] = None) -> list[dict]:
    """Token populer per kategori: toptrending/toptraded/toporganicscore.

    Endpoint: GET /tokens/v2/{category}/{interval}. Dipakai sebagai sumber
    discovery tambahan supaya pool kandidat tidak hanya 30 token terbaru.
    """
    try:
        data = get_json(
            f"{_base(cfg)}/tokens/v2/{category}/{interval}",
            params={"limit": 100},
            headers=_headers(cfg),
            timeout=20,
        )
        return data if isinstance(data, list) else []
    except Exception as e:
        log.warning("jupiter category %s/%s error: %s", category, interval, e)
        return []



def quote(
    input_mint: str,
    output_mint: str,
    amount_raw: int,
    slippage_bps: int = 150,
    swap_mode: str = "ExactIn",
    cfg: Optional[AppConfig] = None,
) -> Optional[dict]:
    """Jupiter quote. amount_raw dalam unit terkecil mint input."""
    try:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(int(amount_raw)),
            "slippageBps": str(int(slippage_bps)),
            "swapMode": swap_mode,
        }
        return get_json(f"{_base(cfg)}/swap/v1/quote", params=params, headers=_headers(cfg), timeout=20)
    except Exception as e:
        log.warning("jupiter quote error: %s", e)
        return None


def build_swap(
    quote_response: dict,
    user_public_key: str,
    slippage_bps: int = 150,
    max_priority_fee_lamports: int = 2_000_000,
    cfg: Optional[AppConfig] = None,
) -> Optional[dict]:
    """Minta Jupiter membangun transaksi swap (base64) yang siap ditandatangani."""
    body = {
        "quoteResponse": quote_response,
        "userPublicKey": user_public_key,
        "wrapAndUnwrapSol": True,
        "dynamicComputeUnitLimit": True,
        "prioritizationFeeLamports": {
            "priorityLevelWithMaxLamports": {
                "maxLamports": int(max_priority_fee_lamports),
                "priorityLevel": "high",
            }
        },
    }
    try:
        return post_json(f"{_base(cfg)}/swap/v1/swap", json=body, headers=_headers(cfg), timeout=30)
    except Exception as e:
        log.warning("jupiter swap build error: %s", e)
        return None
