from __future__ import annotations

import logging
from typing import Optional

from ..http import get_json

log = logging.getLogger("bazooka.rugcheck")

BASE = "https://api.rugcheck.xyz/v1"


def report(mint: str) -> Optional[dict]:
    try:
        return get_json(f"{BASE}/tokens/{mint}/report", timeout=15)
    except Exception as e:
        log.warning("rugcheck error: %s", e)
        return None
