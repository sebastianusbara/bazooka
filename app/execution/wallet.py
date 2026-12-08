from __future__ import annotations

import base64
import json
from typing import Optional


def load_keypair(secret: str):
    """Load keypair solders. Mendukung format:
      - base58 secret (Phantom export, 64-byte)
      - base64 secret (64-byte)
      - hex (128 hex = 64-byte; 64 hex = 32-byte seed; opsional '0x')
      - JSON array (solana-keygen, 64 atau 32 byte)

    Secret TIDAK pernah di-log. Solders di-import lazy supaya paper mode
    tidak butuh dependency ini.
    """
    import base64

    from solders.keypair import Keypair  # type: ignore

    secret = secret.strip()

    # JSON array (solana-keygen / Phantom raw)
    if secret.startswith("["):
        arr = json.loads(secret)
        raw = bytes(int(x) & 0xFF for x in arr)
        return _keypair_from_raw(Keypair, raw)

    # hex
    hexs = secret[2:] if secret.lower().startswith("0x") else secret
    if len(hexs) in (64, 128) and all(c in "0123456789abcdefABCDEF" for c in hexs):
        return _keypair_from_raw(Keypair, bytes.fromhex(hexs))

    # base64 (64-byte secret; kandung + / =)
    if _looks_base64(secret):
        try:
            raw = base64.b64decode(secret, validate=False)
            if len(raw) in (32, 64):
                return _keypair_from_raw(Keypair, raw)
        except Exception:
            pass

    # default: base58
    return Keypair.from_base58_string(secret)


def _keypair_from_raw(Keypair, raw: bytes):
    if len(raw) == 32:
        return Keypair.from_seed(raw)
    if len(raw) == 64:
        return Keypair.from_bytes(raw)
    raise ValueError(f"raw key length {len(raw)} tidak didukung (butuh 32/64 byte)")


def _looks_base64(s: str) -> bool:
    if len(s) < 8 or len(s) % 4 != 0:
        return False
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
    if not set(s).issubset(allowed):
        return False
    # base58 Solana key tidak mengandung + / = ; kalau ada pasti base64
    if any(c in s for c in "+/="):
        return True
    # 88-char base64 vs 88-char base58 ambigu; coba base64 di caller
    return len(s) in (44, 88)


def pubkey_of(secret: str) -> str:
    return str(load_keypair(secret).pubkey())


def sign_versioned_transaction(tx_b64: str, keypair) -> str:
    """Decode base64 VersionedTransaction, sign, return base64 signed."""
    from solders.transaction import VersionedTransaction  # type: ignore

    raw = base64.b64decode(tx_b64)
    tx = VersionedTransaction.from_bytes(raw)
    tx.sign([keypair])
    return base64.b64encode(bytes(tx)).decode("ascii")
