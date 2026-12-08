from __future__ import annotations

import logging
from typing import Optional

from ..http import get_json
from ..models import safe_float

log = logging.getLogger("bazooka.dexscreener")

BASE = "https://api.dexscreener.com"


def token_pairs(mint: str) -> list[dict]:
    try:
        data = get_json(f"{BASE}/latest/dex/tokens/{mint}", timeout=15)
        pairs = data.get("pairs") if isinstance(data, dict) else None
        return [p for p in (pairs or []) if p.get("chainId") == "solana"]
    except Exception as e:
        log.warning("dexscreener error: %s", e)
        return []


def best_pair(mint: str) -> Optional[dict]:
    """Pair dengan likuiditas terbesar (paling representatif harga)."""
    pairs = token_pairs(mint)
    if not pairs:
        return None
    return max(pairs, key=lambda p: safe_float((p.get("liquidity") or {}).get("usd"), 0.0) or 0.0)
