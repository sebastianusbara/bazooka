from datetime import datetime, timedelta, timezone

from app.config import RiskConfig
from app.discovery import Candidate
from app.models import TokenSnapshot
from app.screening.ranking import candidate_pre_score, edge_score


def _snap(**kw):
    base = dict(
        mint="x", name="X", symbol="X", price_usd=1.0,
        liquidity_usd=120_000.0, mcap_usd=300_000.0, holder_count=900,
        top10_pct=12.0, organic_score=65.0, dev_mints=2, lp_locked_pct=100.0,
        mint_authority=None, freeze_authority=None,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=15),
        stats_5m={"priceChange": 8.0, "numBuys": 80, "numSells": 20,
                  "buyVolume": 9000.0, "sellVolume": 2500.0,
                  "numNetBuyers": 30, "numTraders": 45},
        stats_1h={"priceChange": 35.0, "numBuys": 220, "numSells": 90,
                  "buyVolume": 30000.0, "sellVolume": 9000.0, "holderChange": 40.0},
        price_impact_pct=1.0, roundtrip_loss_pct=2.0,
    )
    base.update(kw)
    return TokenSnapshot(**base)


def test_good_token_has_high_edge():
    e = edge_score(_snap(), RiskConfig())
    assert e.score >= 60
    assert not e.vetoed
    assert e.components["flow"] > 60
    assert e.components["safety"] > 60


def test_unmeasurable_roundtrip_vetoed():
    e = edge_score(_snap(roundtrip_loss_pct=None), RiskConfig())
    assert e.vetoed
    assert e.score <= 15


def test_thin_liquidity_vetoed():
    e = edge_score(_snap(liquidity_usd=800.0), RiskConfig())
    assert e.vetoed
    assert e.score <= 15


def test_overheated_momentum_penalized():
    hot = edge_score(_snap(stats_1h={"priceChange": 500.0, "numBuys": 220, "numSells": 90}), RiskConfig())
    mid = edge_score(_snap(), RiskConfig())
    assert hot.components["momentum"] < mid.components["momentum"]


def test_serial_dev_and_overhang_penalized():
    bad = edge_score(_snap(dev_mints=5000, top10_pct=55.0), RiskConfig())
    good = edge_score(_snap(), RiskConfig())
    assert bad.components["safety"] < good.components["safety"]


def test_sweet_spot_beats_falling_knife():
    up = edge_score(_snap(stats_1h={"priceChange": 30.0, "numBuys": 200, "numSells": 80}), RiskConfig())
    down = edge_score(_snap(stats_1h={"priceChange": -35.0, "numBuys": 80, "numSells": 200}), RiskConfig())
    assert up.score > down.score


def _candidate(mint, liq, holders, buys, sells, top10, dev, organic, chg1h):
    return Candidate(
        mint=mint, symbol=mint, name=mint, source="test",
        mcap_usd=max(liq * 2, 5000.0), liquidity_usd=liq, age_minutes=10.0,
        launchpad="pump.fun", dex_id="pumpfun", bonded=False,
        raw={
            "holderCount": holders, "organicScore": organic, "audit": {
                "topHoldersPercentage": top10, "devMints": dev,
            },
            "stats5m": {"numBuys": buys, "numSells": sells},
            "stats1h": {"priceChange": chg1h, "numBuys": buys, "numSells": sells},
        },
    )


def test_pre_score_prefers_flow_and_liquidity():
    best = _candidate("A", 80_000, 800, 90, 10, 12, 2, 70, 30)
    worst = _candidate("B", 2_000, 30, 10, 90, 55, 500, 0, -50)
    assert candidate_pre_score(best) > candidate_pre_score(worst)


def test_micro_profile_penalizes_overhang_harder():
    snap = _snap(top10_pct=40.0)
    general = edge_score(snap, RiskConfig(), profile="general")
    micro = edge_score(snap, RiskConfig(), profile="micro")
    assert micro.components["safety"] < general.components["safety"]
    assert micro.profile == "micro"


def test_dev_balance_penalized():
    clean = edge_score(_snap(dev_balance_pct=0.0), RiskConfig())
    heavy = edge_score(_snap(dev_balance_pct=25.0), RiskConfig())
    assert heavy.components["safety"] < clean.components["safety"]


def test_micro_pre_score_rewards_band():
    low_band = _candidate("A", 6_000, 100, 80, 20, 18, 2, 0, 20)
    high_band = _candidate("B", 6_000, 100, 80, 20, 18, 2, 0, 20)
    low_band.mcap_usd = 7000.0
    high_band.mcap_usd = 14500.0
    assert candidate_pre_score(low_band, "micro") > candidate_pre_score(high_band, "micro")
