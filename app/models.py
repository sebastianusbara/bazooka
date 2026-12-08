from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

# Mint SOL / USDC standar
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: Any) -> Optional[datetime]:
    """Parse timestamp dari berbagai format (epoch ms/s, ISO8601)."""
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            # epoch: tebak ms vs s
            ts = float(value)
            if ts > 1e12:
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        if isinstance(value, str):
            v = value.strip()
            if v.endswith("Z"):
                v = v[:-1] + "+00:00"
            dt = datetime.fromisoformat(v)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except Exception:
        return None
    return None


def safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


MAYHEM_EXTRA_SUPPLY = 1_000_000_000.0          # pump.fun Mayhem mints extra 1b to agent
MAYHEM_TOTAL_SUPPLY = 2_000_000_000.0           # normal pumpfun=1b, mayhem=2b


def is_mayhem(snap) -> bool:
    """pump.fun Mayhem Mode?

    - explicit flag kalau sumbernya sediakan; DAN/ATAU
    - pump.fun + totalSupply ~2b (extra 1b dikasih ke automated agent; normal pumpfun=1b).
    Kalau tidak yakin → False (jangan klaim mayhem tanpa data).
    """
    if getattr(snap, "mayhem_mode", False):
        return True
    ts = getattr(snap, "total_supply", None)
    if ts is None:
        return False
    if not is_pumpfun(getattr(snap, "launchpad", None)):
        return False
    # normal pumpfun=1e9, mayhem=2e9
    return ts >= (MAYHEM_TOTAL_SUPPLY * 0.75)


def text_value(value: Any) -> str:
    """Normalisasi field API yang kadang string, kadang objek (mis. launchpad).

    Dict diambil dari kunci nama yang umum; tipe lain di-string-kan.
    Tujuannya supaya `.lower()` tidak pernah meledak karena dict/None.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("name", "label", "id", "slug", "launchpad", "symbol"):
            v = value.get(key)
            if isinstance(v, str) and v.strip():
                return v
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


def is_pumpfun(launchpad: Optional[str]) -> bool:
    """True kalau launchpad/dex = pump.fun (pumpfun)."""
    lp = text_value(launchpad)
    if not lp:
        return False
    v = lp.lower().replace("-", " ").replace("_", " ").replace(".", " ").strip()
    v = " ".join(v.split())
    return v in ("pump fun", "pumpfun") or v.startswith("pump fun") or v.startswith("pumpfun")


def launchpad_excluded(launchpad: Optional[str], excluded: list[str]) -> bool:
    """True kalau launchpad cocok dengan blocklist (case-insensitive, -/_ dianggap spasi, substring)."""
    lp = text_value(launchpad)
    if not lp or not excluded:
        return False
    norm = " ".join(lp.lower().replace("-", " ").replace("_", " ").split())
    for e in excluded:
        e2 = " ".join(str(e).lower().replace("-", " ").replace("_", " ").split())
        if e2 and e2 in norm:
            return True
    return False


def safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class TokenSnapshot:
    """Data gabungan token dari Jupiter + DexScreener + RugCheck."""

    mint: str
    name: str = ""
    symbol: str = ""
    decimals: int = 6
    created_at: Optional[datetime] = None

    price_usd: float = 0.0
    liquidity_usd: float = 0.0
    fdv_usd: float = 0.0
    mcap_usd: float = 0.0
    holder_count: Optional[int] = None
    top10_pct: Optional[float] = None

    mint_authority: Optional[str] = None
    freeze_authority: Optional[str] = None
    token_program: str = TOKEN_PROGRAM
    transfer_fee: bool = False
    permanent_delegate: Optional[str] = None
    non_transferable: bool = False
    rugged: bool = False
    lp_locked_pct: Optional[float] = None

    dev_wallet: Optional[str] = None
    dev_mints: Optional[int] = None
    dev_migrations: Optional[int] = None
    dev_balance_pct: Optional[float] = None
    launchpad: str = ""

    organic_score: Optional[float] = None
    organic_label: str = ""

    total_supply: Optional[float] = None
    circ_supply: Optional[float] = None
    mayhem_mode: bool = False        # pump.fun Mayhem Mode (extra 1b agent, artificial volume)

    price_impact_pct: Optional[float] = None
    roundtrip_loss_pct: Optional[float] = None

    stats_5m: dict = field(default_factory=dict)
    stats_1h: dict = field(default_factory=dict)
    stats_24h: dict = field(default_factory=dict)

    sources: list[str] = field(default_factory=list)

    @property
    def age_minutes(self) -> Optional[float]:
        if self.created_at is None:
            return None
        return max(0.0, (utcnow() - self.created_at).total_seconds() / 60.0)

    def stat(self, window: str, key: str, default: float = 0.0) -> float:
        stats = {"5m": self.stats_5m, "1h": self.stats_1h, "24h": self.stats_24h}.get(window, {})
        return safe_float(stats.get(key), default) or 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.created_at is not None:
            d["created_at"] = self.created_at.isoformat()
        return d


@dataclass
class FilterResult:
    name: str
    passed: bool
    reason: str
    severity: str = "hard"  # hard | soft


@dataclass
class Score:
    total: float
    components: dict[str, float]
    notes: list[str] = field(default_factory=list)


@dataclass
class Decision:
    action: str  # BUY | SKIP
    mint: str
    symbol: str
    score: float
    reasons: list[str]
    filters: list[FilterResult]
    snapshot: TokenSnapshot
    llm: Optional[dict] = None
    edge: Optional[float] = None
    edge_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "mint": self.mint,
            "symbol": self.symbol,
            "score": round(self.score, 2),
            "edge": round(self.edge, 2) if self.edge is not None else None,
            "edge_notes": self.edge_notes,
            "reasons": self.reasons,
            "filters": [asdict(f) for f in self.filters],
            "llm": self.llm,
        }


@dataclass
class Position:
    id: Optional[int] = None
    mint: str = ""
    symbol: str = ""
    mode: str = "paper"
    entry_price_usd: float = 0.0
    qty: float = 0.0            # token unit (bukan raw)
    orig_qty: float = 0.0
    decimals: int = 6
    cost_usd: float = 0.0
    cost_sol: float = 0.0
    opened_at: Optional[datetime] = None
    high_water_usd: float = 0.0
    entry_liquidity_usd: float = 0.0
    stale_since: Optional[datetime] = None   # sejak kapan harga tidak tersedia
    tp1_done: bool = False
    tp2_done: bool = False
    status: str = "open"        # open | closed
    closed_at: Optional[datetime] = None
    exit_price_usd: Optional[float] = None
    pnl_usd: Optional[float] = None
    close_reason: str = ""


@dataclass
class TradeResult:
    success: bool
    signature: Optional[str] = None
    input_mint: str = ""
    output_mint: str = ""
    amount_in_raw: int = 0
    amount_out_raw: int = 0
    price_usd: float = 0.0
    error: str = ""
