from __future__ import annotations

import json
import logging
from typing import Optional

from ..config import LlmConfig
from ..http import post_json
from ..models import TokenSnapshot

log = logging.getLogger("bazooka.llm")

SYSTEM = (
    "Kamu adalah analis risiko kripto yang skeptis. Tugasmu MENILAI token memecoin, "
    "bukan memprediksi harga. Kamu TIDAK PERNAH mengarang data. Kalau data tidak ada, "
    "kamu bilang tidak tahu. Kamu hanya mengembalikan JSON valid, tanpa teks lain. "
    "Fokus temukan red flag: serial token launcher, organic score rendah, likuiditas tipis, "
    "konsentrasi holder, dev menjual, narasi palsu, tanda honeypot/rug. "
    "Kamu hanya boleh mem-veto (skip), bukan memaksa beli."
)

USER_TMPL = """Analisis token Solana ini. Balas JSON:
{{"verdict": "buy"|"skip", "confidence": 0.0-1.0, "reasons": [..], "red_flags": [..]}}

Data (sudah disaring otomatis, tapi nilai tetap independen):
{data}

Aturan:
- Kalau ada red flag serius atau data penting tidak ada → verdict "skip".
- confidence = keyakinanmu terhadap verdict, bukan peluang profit.
- Jangan mengarang angka. Jangan kasih prediksi harga.
"""


def analyze(snap: TokenSnapshot, cfg: LlmConfig) -> Optional[dict]:
    if not cfg.enabled or not cfg.api_key:
        return None

    data = {
        "mint": snap.mint,
        "name": snap.name,
        "symbol": snap.symbol,
        "launchpad": snap.launchpad,
        "age_minutes": snap.age_minutes,
        "price_usd": snap.price_usd,
        "liquidity_usd": snap.liquidity_usd,
        "mcap_usd": snap.mcap_usd,
        "holder_count": snap.holder_count,
        "top10_pct": snap.top10_pct,
        "mint_authority": snap.mint_authority,
        "freeze_authority": snap.freeze_authority,
        "transfer_fee": snap.transfer_fee,
        "permanent_delegate": snap.permanent_delegate,
        "rugged": snap.rugged,
        "lp_locked_pct": snap.lp_locked_pct,
        "dev_wallet": snap.dev_wallet,
        "dev_mints": snap.dev_mints,
        "dev_migrations": snap.dev_migrations,
        "organic_score": snap.organic_score,
        "organic_label": snap.organic_label,
        "stats_1h": snap.stats_1h,
        "stats_5m": snap.stats_5m,
        "roundtrip_loss_pct": snap.roundtrip_loss_pct,
    }

    payload = {
        "model": cfg.model,
        "temperature": cfg.temperature,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": USER_TMPL.format(data=json.dumps(data, ensure_ascii=False))},
        ],
        "response_format": {"type": "json_object"},
    }

    try:
        resp = post_json(
            f"{cfg.base_url.rstrip('/')}/chat/completions",
            json=payload,
            headers={"authorization": f"Bearer {cfg.api_key}"},
            timeout=cfg.timeout,
        )
        content = resp["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        verdict = str(parsed.get("verdict", "skip")).lower()
        conf = float(parsed.get("confidence", 0.0))
        return {
            "verdict": verdict,
            "confidence": max(0.0, min(1.0, conf)),
            "reasons": parsed.get("reasons", []) or [],
            "red_flags": parsed.get("red_flags", []) or [],
        }
    except Exception as e:
        log.warning("LLM analyze error: %s", e)
        return None
