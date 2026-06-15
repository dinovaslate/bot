from datetime import datetime, timezone

from bot1_v3_latest.models import OrderFlowSnapshot
from bot1_v3_latest.scoring.bayesian_momentum_scorer import BayesianMomentumScorer


def test_healthy_retail_pump_probability_high():
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=30,
        total_sell_volume_sol=12,
        unique_buy_wallets=60,
        whale_concentration_pct=15,
        wallet_diversity_score=0.95,
        tx_velocity_per_sec=5,
        honeypot_score=0.05,
    )
    score = BayesianMomentumScorer().score(snapshot)
    assert score.probability > 0.85


def test_whale_pump_probability_penalized_not_hard_rejected():
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=10,
        total_sell_volume_sol=1,
        unique_buy_wallets=2,
        whale_concentration_pct=80,
        wallet_diversity_score=0.1,
        tx_velocity_per_sec=5,
        honeypot_score=0.1,
    )
    score = BayesianMomentumScorer().score(snapshot)
    assert 0.01 < score.probability < 0.15
    assert "whale_concentration=>70%" in score.signals_against


def test_hard_reject_honeypot():
    snapshot = OrderFlowSnapshot(timestamp=datetime.now(timezone.utc), buy_tx_count=5, honeypot_score=0.9)
    assert BayesianMomentumScorer().score(snapshot).probability == 0.001


def test_recent_buy_pressure_is_scoring_signal():
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=8,
        total_sell_volume_sol=9,
        unique_buy_wallets=12,
        whale_concentration_pct=25,
        wallet_diversity_score=0.80,
        tx_velocity_per_sec=5,
        recent_buy_tx_count=5,
        recent_sell_tx_count=1,
        recent_unique_buyers=5,
        recent_unique_sellers=1,
        recent_buy_sell_ratio=3.0,
        buy_pressure_score=0.80,
        buy_pressure_still_present=True,
        honeypot_score=0.15,
    )

    score = BayesianMomentumScorer().score(snapshot)

    assert "buy_pressure=dominant" in score.signals_for
