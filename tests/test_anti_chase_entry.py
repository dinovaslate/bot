from datetime import datetime, timezone

from bot1_v3_latest.config import EntryConfig
from bot1_v3_latest.decision_engine.entry_logic import EntryDecisionEngine
from bot1_v3_latest.models import MomentumScore, OrderFlowSnapshot


def test_tier_s_near_rolling_high_waits_for_pullback():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        buy_tx_count=8,
        sell_tx_count=0,
        unique_buy_wallets=8,
        wallet_diversity_score=0.90,
        whale_concentration_pct=18.0,
        tx_velocity_per_sec=4.0,
        current_price=1.92,
        first_price=1.00,
        min_price=1.00,
        max_price=1.92,
        rolling_price_change_pct=92.0,
        price_extension_from_low_pct=92.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)

    decision = engine.evaluate("CA", snapshot, momentum)

    assert decision.action == "WATCH"
    assert decision.reason == "ANTI_CHASE_WAIT_FOR_PULLBACK"


def test_tier_s_after_pullback_can_enter():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        buy_tx_count=8,
        sell_tx_count=1,
        unique_buy_wallets=8,
        wallet_diversity_score=0.90,
        whale_concentration_pct=18.0,
        tx_velocity_per_sec=4.0,
        current_price=1.80,
        first_price=1.00,
        min_price=1.00,
        max_price=1.92,
        rolling_price_change_pct=80.0,
        price_extension_from_low_pct=80.0,
        price_pullback_from_high_pct=6.25,
        price_range_position_pct=86.956522,
    )
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)

    decision = engine.evaluate("CA", snapshot, momentum)

    assert decision.action == "ENTRY"
    assert decision.reason == "BAYESIAN_TIER_S_ENTRY"


def test_tier_s_peak_gate_blocks_moderate_spike_before_old_anti_chase():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=4.0,
        total_sell_volume_sol=0.5,
        buy_tx_count=5,
        sell_tx_count=1,
        unique_buy_wallets=5,
        wallet_diversity_score=0.85,
        whale_concentration_pct=22.0,
        tx_velocity_per_sec=6.0,
        current_price=1.40,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=40.0,
        price_extension_from_low_pct=40.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)

    decision = engine.evaluate("CA_PEAK_GATE", snapshot, momentum)

    assert decision.action == "WATCH"
    assert decision.reason == "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"


def test_tier_s_peak_gate_enters_after_pullback_reclaim():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)
    first_high = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=4.0,
        total_sell_volume_sol=0.5,
        buy_tx_count=5,
        sell_tx_count=1,
        unique_buy_wallets=5,
        wallet_diversity_score=0.85,
        whale_concentration_pct=22.0,
        tx_velocity_per_sec=6.0,
        current_price=1.40,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=40.0,
        price_extension_from_low_pct=40.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )
    pullback = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=4.2,
        total_sell_volume_sol=0.6,
        buy_tx_count=6,
        sell_tx_count=2,
        unique_buy_wallets=6,
        wallet_diversity_score=0.85,
        whale_concentration_pct=22.0,
        tx_velocity_per_sec=6.0,
        current_price=1.36,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=36.0,
        price_extension_from_low_pct=36.0,
        price_pullback_from_high_pct=2.857143,
        price_range_position_pct=90.0,
    )
    reclaim = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=5.0,
        total_sell_volume_sol=0.7,
        buy_tx_count=7,
        sell_tx_count=2,
        unique_buy_wallets=7,
        wallet_diversity_score=0.88,
        whale_concentration_pct=20.0,
        tx_velocity_per_sec=6.0,
        current_price=1.385,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=38.5,
        price_extension_from_low_pct=38.5,
        price_pullback_from_high_pct=1.071429,
        price_range_position_pct=96.25,
    )

    assert engine.evaluate("CA_RECLAIM", first_high, momentum).reason == "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"
    assert engine.evaluate("CA_RECLAIM", pullback, momentum).reason == "TIER_S_PEAK_GATE_WAIT_FOR_RECLAIM"
    decision = engine.evaluate("CA_RECLAIM", reclaim, momentum)

    assert decision.action == "ENTRY"
    assert decision.reason == "BAYESIAN_TIER_S_ENTRY"


def test_tier_s_peak_gate_allows_strong_breakout_continuation_without_pullback():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)
    first_high = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=5.0,
        total_sell_volume_sol=0.5,
        buy_tx_count=6,
        sell_tx_count=1,
        unique_buy_wallets=6,
        wallet_diversity_score=0.88,
        whale_concentration_pct=22.0,
        tx_velocity_per_sec=8.0,
        current_price=1.40,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=40.0,
        price_extension_from_low_pct=40.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )
    continuation = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=6.5,
        total_sell_volume_sol=0.6,
        buy_tx_count=8,
        sell_tx_count=1,
        unique_buy_wallets=8,
        wallet_diversity_score=0.90,
        whale_concentration_pct=20.0,
        tx_velocity_per_sec=9.0,
        current_price=1.41,
        first_price=1.00,
        min_price=1.00,
        max_price=1.41,
        rolling_price_change_pct=41.0,
        price_extension_from_low_pct=41.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )

    first = engine.evaluate("CA_BREAKOUT", first_high, momentum)
    second = engine.evaluate("CA_BREAKOUT", continuation, momentum)

    assert first.action == "WATCH"
    assert first.reason == "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"
    assert second.action == "ENTRY"
    assert second.reason == "BAYESIAN_TIER_S_BREAKOUT_CONTINUATION"


def test_tier_s_peak_gate_rejects_weak_breakout_continuation():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85))
    momentum = MomentumScore(0.91, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)
    first_high = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=4.0,
        total_sell_volume_sol=0.6,
        buy_tx_count=5,
        sell_tx_count=1,
        unique_buy_wallets=5,
        wallet_diversity_score=0.80,
        whale_concentration_pct=28.0,
        tx_velocity_per_sec=8.0,
        current_price=1.40,
        first_price=1.00,
        min_price=1.00,
        max_price=1.40,
        rolling_price_change_pct=40.0,
        price_extension_from_low_pct=40.0,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )
    weak_continuation = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=4.5,
        total_sell_volume_sol=1.8,
        buy_tx_count=6,
        sell_tx_count=3,
        unique_buy_wallets=4,
        wallet_diversity_score=0.70,
        whale_concentration_pct=35.0,
        tx_velocity_per_sec=9.0,
        current_price=1.405,
        first_price=1.00,
        min_price=1.00,
        max_price=1.405,
        rolling_price_change_pct=40.5,
        price_extension_from_low_pct=40.5,
        price_pullback_from_high_pct=0.0,
        price_range_position_pct=100.0,
    )

    assert engine.evaluate("CA_WEAK_BREAKOUT", first_high, momentum).reason == "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"
    decision = engine.evaluate("CA_WEAK_BREAKOUT", weak_continuation, momentum)

    assert decision.action == "WATCH"
    assert decision.reason == "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"


def test_recent_sell_pressure_cooldown_blocks_immediate_tier_s_reversal():
    engine = EntryDecisionEngine(EntryConfig(tier_s_min_probability=0.85, entry_sell_pressure_cooldown_ticks=1))
    momentum = MomentumScore(0.93, "HIGH", "ENTRY", ["healthy flow"], [], 0.80)
    sell_pressure = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=2.0,
        total_sell_volume_sol=3.0,
        buy_tx_count=6,
        sell_tx_count=3,
        unique_buy_wallets=6,
        wallet_diversity_score=0.88,
        whale_concentration_pct=18.0,
        tx_velocity_per_sec=4.0,
        current_price=1.00,
        first_price=0.95,
        min_price=0.95,
        max_price=1.02,
        price_pullback_from_high_pct=1.960784,
        price_range_position_pct=71.428571,
        recent_buy_sell_ratio=0.8,
        recent_unique_buyers=2,
        buy_pressure_score=0.45,
        buy_pressure_still_present=False,
    )
    recovered = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=6.0,
        total_sell_volume_sol=1.0,
        buy_tx_count=8,
        sell_tx_count=3,
        unique_buy_wallets=8,
        wallet_diversity_score=0.90,
        whale_concentration_pct=16.0,
        tx_velocity_per_sec=4.0,
        current_price=1.01,
        first_price=0.95,
        min_price=0.95,
        max_price=1.02,
        price_pullback_from_high_pct=0.980392,
        price_range_position_pct=85.714286,
        recent_buy_sell_ratio=3.0,
        recent_unique_buyers=5,
        buy_pressure_score=0.80,
        buy_pressure_still_present=True,
    )

    first = engine.evaluate("CA_SELL_PRESSURE_COOLDOWN", sell_pressure, momentum)
    second = engine.evaluate("CA_SELL_PRESSURE_COOLDOWN", recovered, momentum)
    third = engine.evaluate("CA_SELL_PRESSURE_COOLDOWN", recovered, momentum)

    assert first.action == "WATCH"
    assert first.reason == "ENTRY_BLOCK_SELL_VOLUME_PRESSURE"
    assert second.action == "WATCH"
    assert second.reason == "ENTRY_BLOCK_RECENT_SELL_PRESSURE_COOLDOWN"
    assert third.action == "ENTRY"
