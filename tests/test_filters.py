from datetime import datetime, timedelta, timezone

from app.config import FilterConfig, ScoreConfig, LlmConfig
from app.models import TOKEN_2022_PROGRAM, TokenSnapshot
from app.screening.evaluate import evaluate_snapshot
from app.screening.filters import apply_filters, hard_failed

# Fixture nyata: token "Roburt" (The Poor Dad) yang kita tarik dari Jupiter/RugCheck.
ROBURT = TokenSnapshot(
    mint="9Z1w63pzoHGo3jys5qxGYCQHiqvAcdQsCTFyhP2wpump",
    name="The Poor Dad",
    symbol="Roburt",
    decimals=6,
    created_at=datetime.now(timezone.utc) - timedelta(minutes=15),
    price_usd=0.00000718,
    liquidity_usd=3760.0,
    fdv_usd=7184.0,
    mcap_usd=7184.0,
    holder_count=169,
    top10_pct=22.5,
    mint_authority=None,
    freeze_authority=None,
    token_program=TOKEN_2022_PROGRAM,
    transfer_fee=False,
    rugged=False,
    lp_locked_pct=100.0,
    dev_mints=4082,          # serial launcher
    dev_migrations=78,
    organic_score=0.0,
    organic_label="low",
    launchpad="pump.fun",
    stats_1h={"priceChange": 232.0, "numBuys": 666, "numSells": 408, "holderChange": 207.0},
    stats_5m={"priceChange": 63.44, "numBuys": 389, "numSells": 239},
    sources=["jupiter", "rugcheck"],
)


def test_roburt_is_rejected():
    cfg = FilterConfig()
    filters = apply_filters(ROBURT, cfg, roundtrip_loss_pct=3.0)
    failed_names = {f.name for f in hard_failed(filters)}
    # minimal harus gagal karena: likuiditas tipis, umur, serial dev, organic rendah
    assert "min_liquidity" in failed_names
    assert "min_age" in failed_names
    assert "dev_history" in failed_names
    assert "organic_score" in failed_names


def test_evaluate_skip_on_roburt():
    d = evaluate_snapshot(
        ROBURT, FilterConfig(), ScoreConfig(), LlmConfig(enabled=False),
        roundtrip_loss_pct=3.0, use_llm=False,
    )
    assert d.action == "SKIP"
    assert d.score < ScoreConfig().buy_threshold


def test_honeypot_rejected_when_no_sell_route():
    snap = TokenSnapshot(mint="x", name="Honey", symbol="HONEY", created_at=datetime.now(timezone.utc) - timedelta(hours=2),
                         price_usd=1.0, liquidity_usd=100000.0, holder_count=500, top10_pct=10.0,
                         organic_score=80.0, lp_locked_pct=100.0, dev_mints=1, sources=["jupiter"])
    filters = apply_filters(snap, FilterConfig(), roundtrip_loss_pct=None)
    assert "roundtrip_sellable" in {f.name for f in hard_failed(filters)}


def test_mint_authority_active_rejected():
    snap = TokenSnapshot(mint="x", name="M", symbol="M", created_at=datetime.now(timezone.utc) - timedelta(hours=2),
                         price_usd=1.0, liquidity_usd=100000.0, holder_count=500, top10_pct=10.0,
                         organic_score=80.0, lp_locked_pct=100.0, dev_mints=1,
                         mint_authority="SomeWalletAddress1111111111111111111111111", sources=["jupiter"])
    filters = apply_filters(snap, FilterConfig(), roundtrip_loss_pct=2.0)
    assert "mint_authority_revoked" in {f.name for f in hard_failed(filters)}
