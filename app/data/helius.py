from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from ..models import safe_int

log = logging.getLogger("bazooka.helius")

HELIUS_RPC = "https://mainnet.helius-rpc.com/?api-key={key}"


def _rpc_url(key: str) -> str:
    return HELIUS_RPC.format(key=key)


def _call(key: str, method: str, params: Any, timeout: float = 20.0) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    resp = httpx.post(_rpc_url(key), json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError(f"Helius {method} error: {data['error']}")
    return data.get("result")


def get_asset(mint: str, key: str) -> Optional[dict]:
    """DAS getAsset — metadata + authority + supply."""
    try:
        return _call(key, "getAsset", {"id": mint})
    except Exception as e:
        log.warning("helius getAsset error: %s", e)
        return None


def verify_onchain(mint: str, key: str) -> Optional[dict]:
    """Ringkas verifikasi on-chain dari Helius DAS.

    Kembalikan None kalau gagal (caller tidak boleh menganggap aman).
    """
    asset = get_asset(mint, key)
    if not asset:
        return None
    info = asset.get("token_info") or {}
    authorities = asset.get("authorities") or []
    ownership = asset.get("ownership") or {}
    content = asset.get("content") or {}

    def _auth(role: str) -> Optional[str]:
        for a in authorities:
            if a.get("scopes") == [role] or role in (a.get("scopes") or []):
                return a.get("address")
        return None

    mint_authority = info.get("mint_authority") or _auth("mint_authority")
    freeze_authority = info.get("freeze_authority") or _auth("freeze_authority")

    return {
        "mint_authority": mint_authority,
        "freeze_authority": freeze_authority,
        "supply": safe_int(info.get("supply"), None),
        "decimals": safe_int(info.get("decimals"), None),
        "token_program": info.get("token_program"),
        "symbol": (info.get("symbol") or (content.get("metadata") or {}).get("symbol") or ""),
        "name": (info.get("name") or (content.get("metadata") or {}).get("name") or ""),
        "frozen": bool(ownership.get("frozen")),
    }


def get_token_accounts(owner: str, key: str, mint: Optional[str] = None, limit: int = 100) -> list[dict]:
    """Helius getTokenAccounts."""
    params: dict[str, Any] = {"owner": owner, "limit": limit, "displayOptions": {}}
    if mint:
        params["mint"] = mint
    try:
        res = _call(key, "getTokenAccounts", params)
        return (res or {}).get("token_accounts", []) if isinstance(res, dict) else []
    except Exception as e:
        log.warning("helius getTokenAccounts error: %s", e)
        return []


def address_transactions(address: str, key: str, limit: int = 50) -> list[dict]:
    """Riwayat transaksi ter-parse Helius (untuk cek aktivitas dev wallet)."""
    try:
        resp = httpx.get(
            f"https://api.helius.xyz/v0/addresses/{address}/transactions",
            params={"api-key": key, "limit": limit},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []
    except Exception as e:
        log.warning("helius address_transactions error: %s", e)
        return []
