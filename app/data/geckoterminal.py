"""GeckoTerminal discovery untuk pool Solana yang baru dibuat.

Jupiter `/tokens/v2/recent` dibatasi ~30 token, terlalu sempit untuk mencari
micro-cap $5k-$15k. GeckoTerminal `new_pools` memberi 20 pool per halaman
(maks beberapa halaman) lengkap dengan harga, FDV, reserve, umur pool, dan
jumlah buy/sell per window. Data ini dipakai HANYA untuk discovery/pre-ranking;
verifikasi risiko tetap lewat snapshot + hard filter Bazooka.

API publik, tanpa key. Gagal/rate-limit → list kosong (tidak memecahkan scan).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..config import AppConfig
from ..http import get_json

log = logging.getLogger("bazooka.geckoterminal")

BASE = "https://api.geckoterminal.com/api/v2"
NETWORK = "solana"


def new_pools(pages: int = 3, cfg: Optional[AppConfig] = None) -> list[dict[str, Any]]:
    """Ambil pool baru (default 3 halaman = maks ~60 pool)."""
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        try:
            data = get_json(
                f"{BASE}/networks/{NETWORK}/new_pools",
                params={"page": page},
                timeout=20,
            )
        except Exception as e:
            log.warning("geckoterminal new_pools page=%s error: %s", page, e)
            break
        items = (data or {}).get("data") or []
        out.extend(items)
        if len(items) < 20:
            break
    return out
