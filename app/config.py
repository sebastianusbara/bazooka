from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]

PUBLIC_MAINNET_RPC = "https://api.mainnet-beta.solana.com"
HELIUS_MAINNET_RPC = "https://mainnet.helius-rpc.com/?api-key={key}"

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass


def _build(cls, data: Optional[dict]):
    data = data or {}
    known = {f.name for f in dataclasses.fields(cls)}
    kwargs = {k: v for k, v in data.items() if k in known}
    return cls(**kwargs)


def _env(key: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get(key)
    if v in (None, ""):
        # backward-compat: nama env lama SOLPILOT_*
        legacy = key.replace("BAZOOKA_", "SOLPILOT_", 1) if key.startswith("BAZOOKA_") else key
        v = os.environ.get(legacy)
    return v if v not in (None, "") else default


@dataclass
class FilterConfig:
    min_liquidity_usd: float = 30000.0
    min_mcap_usd: float = 5000.0        # tolak kalau market cap < ini (0 = mati)
    min_age_minutes: float = 0.0        # 0 = tanpa batas umur minimum
    max_top10_pct: float = 25.0
    max_dev_mints: int = 10
    min_holders: int = 50
    min_organic_score: float = 20.0
    max_price_impact_pct: float = 5.0
    max_roundtrip_loss_pct: float = 10.0
    max_lp_unlocked_pct: float = 50.0   # LP burned/locked >= sisa ini
    require_mint_revoked: bool = True
    require_freeze_revoked: bool = True
    reject_token_2022_transfer_fee: bool = True
    reject_permanent_delegate: bool = True
    reject_non_transferable: bool = True
    reject_unknown: bool = True
    allowed_launchpads: list[str] = field(default_factory=list)  # kosong = semua
    # launchpad yang di-exclude (case-insensitive substring), default Dynamic BC / Meteora DBC
    excluded_launchpads: list[str] = field(
        default_factory=lambda: [
            "dynamic bc", "dynamic-bc", "dynamic_bc", "dynamicbc",
            "dynamic bonding curve", "dynamic-bonding-curve",
            "meteora-dbc", "meteora dbc", "meteora-dynamic-bonding-curve", "dbc",
        ]
    )
    blocked_mints: list[str] = field(default_factory=list)


@dataclass
class ScoreConfig:
    buy_threshold: float = 32.0
    weights: dict[str, float] = field(
        default_factory=lambda: {
            "liquidity": 1.0,
            "organic": 1.2,
            "holders": 0.7,
            "holder_growth": 0.8,
            "buy_pressure": 1.0,
            "momentum": 1.0,
            "safety": 1.3,
            "age": 0.5,
        }
    )


@dataclass
class RiskConfig:
    max_trade_sol: float = 0.05
    risk_pct_of_wallet: float = 0.01        # 1% wallet per trade
    max_open_positions: int = 3
    max_entries_per_day: int = 0            # 0 = tanpa batas; kuota entry BUY per hari (UTC)
    max_consecutive_losses: int = 0         # 0 = mati; N loss beruntun sehari → stop beli
    daily_loss_limit_pct: float = 10.0
    cooldown_after_loss_minutes: int = 0    # mint kena stop → skip selama N menit (0 = mati)
    max_pool_share: float = 0.005           # posisi <= 0.5% likuiditas pool
    min_trade_sol: float = 0.005
    slippage_bps: int = 150
    stop_loss_pct: float = 18.0
    tp1_pct: float = 50.0
    tp1_fraction: float = 0.33
    tp2_pct: float = 100.0
    tp2_fraction: float = 0.33
    trailing_pct: float = 25.0
    max_hold_minutes: int = 60
    # time stop hanya jalan kalau profit masih di bawah ini (%).
    # 0 = hanya posisi yang tidak profit; naikkan supaya winner dibiarkan jalan.
    time_stop_min_profit_pct: float = 0.0
    liquidity_drop_pct: float = 30.0
    sell_on_bonded: bool = False    # jual sisa posisi saat token graduated/bonded ke AMM
    # harga hilang dari price feed: setelah N menit, paksa exit (0 = mati).
    # Mencegah posisi nyangkut selamanya dan memakan slot max_open_positions.
    stale_price_exit_minutes: int = 0
    max_priority_fee_lamports: int = 2_000_000


@dataclass
class LlmConfig:
    enabled: bool = True
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: Optional[str] = None
    timeout: float = 30.0
    veto_confidence: float = 0.6            # LLM hanya boleh veto, tidak boleh upgrade
    temperature: float = 0.0


@dataclass
class AppConfig:
    mode: str = "paper"                     # paper | live
    live_confirm_env: str = "BAZOOKA_LIVE"
    loop_seconds: int = 20                  # irama cek exit posisi
    # scan kandidat baru tiap N detik; 0 = tiap loop (perilaku lama).
    # Exit tetap dicek tiap loop_seconds supaya stop loss tidak ikut melambat.
    scan_interval_seconds: int = 0
    max_candidates_per_loop: int = 10
    discovery_recent_limit: int = 40
    watchlist: list[str] = field(default_factory=list)
    paper_start_sol: float = 1.0
    paper_fee_pct: float = 0.3              # fee pump.fun/raydium ~0.25-1%
    db_path: str = "data/bazooka.db"
    kill_switch_file: str = "STOP"
    probe_sol: float = 0.01                 # ukuran probe quote
    rpc_url: str = "https://api.mainnet-beta.solana.com"
    helius_api_key: Optional[str] = None
    private_key: Optional[str] = None
    jupiter_api_key: Optional[str] = None
    jupiter_base: str = "https://lite-api.jup.ag"
    filters: FilterConfig = field(default_factory=FilterConfig)
    score: ScoreConfig = field(default_factory=ScoreConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)

    # ---- helpers ----
    def is_live(self) -> bool:
        return self.mode == "live"

    def live_armed(self) -> bool:
        """Live mode wajib: mode=live DAN env konfirmasi == YES."""
        return self.is_live() and (_env(self.live_confirm_env) or "").upper() == "YES"

    def kill_switch_path(self) -> Path:
        return ROOT / self.kill_switch_file

    def db_full_path(self) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else ROOT / p


def load_config(path: Optional[str] = None) -> AppConfig:
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text()) or {}

    llm_raw = raw.get("llm", {}) or {}
    # API key dari env (JANGAN simpan di yaml)
    llm_key = (
        _env("BAZOOKA_LLM_API_KEY")
        or _env("DEEPSEEK_API_KEY")
        or _env("OPENROUTER_API_KEY")
        or llm_raw.get("api_key")
    )
    llm_raw = {**llm_raw, "api_key": llm_key}

    cfg = AppConfig(
        **{k: v for k, v in raw.items() if k in {f.name for f in dataclasses.fields(AppConfig)}
           and k not in {"filters", "score", "risk", "llm"}},
        filters=_build(FilterConfig, raw.get("filters")),
        score=_build(ScoreConfig, raw.get("score")),
        risk=_build(RiskConfig, raw.get("risk")),
        llm=_build(LlmConfig, llm_raw),
    )

    # env overrides utama
    cfg.mode = (_env("BAZOOKA_MODE", cfg.mode) or "paper").lower()
    cfg.helius_api_key = _env("HELIUS_API_KEY", _env("HELIUS_APIKEY", cfg.helius_api_key))
    # precedence RPC: BAZOOKA_RPC_URL > HELIUS_API_KEY > default publik
    explicit_rpc = _env("BAZOOKA_RPC_URL")
    if explicit_rpc:
        cfg.rpc_url = explicit_rpc
    elif cfg.helius_api_key and cfg.rpc_url in (PUBLIC_MAINNET_RPC, "", None):
        cfg.rpc_url = HELIUS_MAINNET_RPC.format(key=cfg.helius_api_key)
    cfg.private_key = _env("BAZOOKA_PRIVATE_KEY", cfg.private_key)
    cfg.jupiter_api_key = _env("JUPITER_API_KEY", cfg.jupiter_api_key)
    db_path_env = _env("BAZOOKA_DB_PATH")
    if db_path_env:
        cfg.db_path = db_path_env
    return cfg
