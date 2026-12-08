from datetime import datetime, timedelta, timezone

from app.config import ScoreConfig
from app.models import TokenSnapshot
from app.screening.scoring import score_token


def _snap(**kw):
    base = dict(
        mint="x", name="X", symbol="X", price_usd=1.0, liquidity_usd=200000.0,
        holder_count=1000, top10_pct=12.0, organic_score=70.0, dev_mints=1,
        created_at=datetime.now(timezone.utc) - timedelta(hours=3),
        stats_1h={"priceChange": 40.0, "numBuys": 200, "numSells": 100, "holderChange": 30.0},
    )
    base.update(kw)
    return TokenSnapshot(**base)


def test_good_token_scores_high():
    s = score_token(_snap(), ScoreConfig())
    assert s.total >= 65
    assert s.components["buy_pressure"] > 60
    assert s.components["safety"] >= 80


def test_serial_dev_kills_safety():
    s = score_token(_snap(dev_mints=5000), ScoreConfig())
    assert s.components["safety"] < 60
    assert s.total < score_token(_snap(), ScoreConfig()).total


def test_overheated_momentum_penalized():
    hot = score_token(_snap(stats_1h={"priceChange": 1000.0, "numBuys": 200, "numSells": 100}), ScoreConfig())
    mid = score_token(_snap(stats_1h={"priceChange": 50.0, "numBuys": 200, "numSells": 100}), ScoreConfig())
    assert hot.components["momentum"] < mid.components["momentum"]


def test_rugged_safety_zero():
    s = score_token(_snap(rugged=True), ScoreConfig())
    assert s.components["safety"] == 0
