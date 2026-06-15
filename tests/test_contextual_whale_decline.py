from datetime import datetime, timedelta, timezone

from bot1_v3_latest.config import EntryConfig
from bot1_v3_latest.decision_engine.entry_logic import EntryDecisionEngine
from bot1_v3_latest.models import MomentumScore, OrderFlowSnapshot


def _healthy_rescue_snapshot() -> OrderFlowSnapshot:
    return OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=3.0,
        total_sell_volume_sol=0.5,
        buy_tx_count=5,
        sell_tx_count=1,
        unique_buy_wallets=4,
        unique_sell_wallets=1,
        whale_concentration_pct=35.0,
        wallet_diversity_score=0.72,
        honeypot_score=0.20,
        max_price_impact_pct=5.0,
    )


def _strict_rescue_snapshot() -> OrderFlowSnapshot:
    return OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=6.0,
        total_sell_volume_sol=1.0,
        buy_tx_count=8,
        sell_tx_count=1,
        unique_buy_wallets=7,
        unique_sell_wallets=1,
        recent_buy_volume_sol=3.0,
        recent_sell_volume_sol=0.4,
        recent_buy_tx_count=5,
        recent_sell_tx_count=1,
        recent_unique_buyers=5,
        recent_unique_sellers=1,
        recent_buy_sell_ratio=7.5,
        buy_pressure_score=0.82,
        buy_pressure_still_present=True,
        whale_concentration_pct=24.0,
        wallet_diversity_score=0.86,
        honeypot_score=0.18,
        max_price_impact_pct=4.0,
        current_price=1.08,
        first_price=1.00,
        min_price=1.00,
        max_price=1.10,
        rolling_price_change_pct=8.0,
        price_extension_from_low_pct=8.0,
        price_pullback_from_high_pct=1.818182,
        price_range_position_pct=80.0,
    )


def test_early_high_whale_concentration_stays_watch_until_more_evidence():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        buy_tx_count=1,
        unique_buy_wallets=1,
        whale_concentration_pct=100.0,
        wallet_diversity_score=0.0,
        honeypot_score=0.65,
    )
    momentum = MomentumScore(0.001, "VERY_LOW", "DECLINE", [], ["whale_concentration=>70%"], 0.5)

    decision = engine.evaluate("CA", snapshot, momentum)

    assert decision.action == "WATCH"
    assert decision.reason == "LOW_PROBABILITY_RESCUE_LANE_ACTIVE"


def test_confirmed_whale_only_flow_declines():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        buy_tx_count=5,
        unique_buy_wallets=2,
        whale_concentration_pct=82.0,
        wallet_diversity_score=0.2,
        honeypot_score=0.55,
        suspicious_patterns=["WHALE_PUMP"],
    )
    momentum = MomentumScore(0.05, "VERY_LOW", "DECLINE", [], ["whale_concentration=>70%"], 0.5)

    decision = engine.evaluate("CA", snapshot, momentum)

    assert decision.action == "DECLINE"
    assert decision.reason == "ADVERSARIAL_PATTERN:WHALE_PUMP"


def test_fast_tick_momentum_rescue_enters_before_tier_a_delay():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    snapshot = _healthy_rescue_snapshot()

    first = engine.evaluate("CA", snapshot, MomentumScore(0.30, "VERY_LOW", "DECLINE", [], [], 0.5))
    second = engine.evaluate("CA", snapshot, MomentumScore(0.58, "LOW", "WAIT", ["improving flow"], [], 0.5))

    assert first.action == "WATCH"
    assert second.action == "ENTRY"
    assert second.reason == "FAST_TICK_MOMENTUM_RESCUE_ENTRY"


def test_fast_tick_momentum_rescue_can_be_disabled():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120, fast_rescue_entry_enabled=False))
    snapshot = _healthy_rescue_snapshot()

    first = engine.evaluate("CA", snapshot, MomentumScore(0.30, "VERY_LOW", "DECLINE", [], [], 0.5))
    second = engine.evaluate("CA", snapshot, MomentumScore(0.58, "LOW", "WAIT", ["improving flow"], [], 0.5))

    assert first.action == "WATCH"
    assert second.action == "WATCH"
    assert second.reason == "BAYESIAN_TIER_B_WATCH_ONLY"


def test_declined_candidate_can_be_rescued_by_later_tick_momentum():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    state = engine.register_signal("CA")
    state.declined = True
    state.decline_reason = "CANDIDATE_TIMEOUT_NO_ENTRY_CONFIRMATION"
    state.declined_at = datetime.now(timezone.utc)
    state.last_probability = 0.20

    decision = engine.evaluate("CA", _healthy_rescue_snapshot(), MomentumScore(0.58, "LOW", "WAIT", ["recovered flow"], [], 0.5))

    assert decision.action == "ENTRY"
    assert decision.reason == "RESCUE_LANE_RECOVERED_FROM:CANDIDATE_TIMEOUT_NO_ENTRY_CONFIRMATION"


def test_strict_rescue_waits_until_candidate_is_tier_s():
    engine = EntryDecisionEngine(EntryConfig(
        candidate_timeout_seconds=120,
        strict_rescue_entry_enabled=True,
        rescue_min_probability=0.70,
    ))
    state = engine.register_signal("CA")
    state.declined = True
    state.decline_reason = "PENDING_ENTRY_TIER_S_DEGRADED"
    state.declined_at = datetime.now(timezone.utc)
    state.last_probability = 0.61

    decision = engine.evaluate("CA", _strict_rescue_snapshot(), MomentumScore(0.82, "HIGH", "ENTRY", ["recovered flow"], [], 0.8))

    assert decision.action == "WATCH"
    assert decision.reason == "STRICT_RESCUE_WAITING_FOR_TIER_S"


def test_strict_rescue_enters_only_after_tier_s_recovery():
    engine = EntryDecisionEngine(EntryConfig(
        candidate_timeout_seconds=120,
        strict_rescue_entry_enabled=True,
        rescue_min_probability=0.70,
        strict_rescue_size_multiplier=0.50,
        tier_s_size_usd=20.0,
    ))
    state = engine.register_signal("CA")
    state.declined = True
    state.decline_reason = "PENDING_ENTRY_TIER_S_DEGRADED"
    state.declined_at = datetime.now(timezone.utc)
    state.last_probability = 0.61

    decision = engine.evaluate("CA", _strict_rescue_snapshot(), MomentumScore(0.91, "HIGH", "ENTRY", ["recovered flow"], [], 0.8))

    assert decision.action == "ENTRY"
    assert decision.tier.value == "TIER_S"
    assert decision.reason == "STRICT_RESCUE_TIER_S_RECOVERED_FROM:PENDING_ENTRY_TIER_S_DEGRADED"
    assert decision.size_usd == 10.0
    assert engine.candidates["CA"].rescue_attempts == 1


def test_tier_a_waits_for_stable_confirmation():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120, rescue_enabled=False))
    state = engine.register_signal("CA")
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=30)
    snapshot = _healthy_rescue_snapshot()

    first = engine.evaluate("CA", snapshot, MomentumScore(0.80, "HIGH", "ENTRY", ["healthy flow"], [], 0.5))
    second = engine.evaluate("CA", snapshot, MomentumScore(0.80, "HIGH", "ENTRY", ["healthy flow"], [], 0.5))
    third = engine.evaluate("CA", snapshot, MomentumScore(0.80, "HIGH", "ENTRY", ["healthy flow"], [], 0.5))

    assert first.action == "WATCH"
    assert first.reason == "TIER_A_WAITING_FOR_STABLE_CONFIRMATION"
    assert second.action == "WATCH"
    assert third.action == "ENTRY"
    assert third.reason == "BAYESIAN_TIER_A_MONITOR_CONFIRM"


def test_tier_a_disabled_safe_mode_does_not_enter():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120, rescue_enabled=False, tier_a_size_usd=0.0))
    state = engine.register_signal("CA")
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=30)
    snapshot = _healthy_rescue_snapshot()

    decision = engine.evaluate("CA", snapshot, MomentumScore(0.80, "HIGH", "ENTRY", ["healthy flow"], [], 0.5))

    assert decision.action == "WATCH"
    assert decision.reason == "TIER_A_DISABLED_SAFE_MODE"


def test_tier_a_sell_volume_pressure_blocks_entry():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    state = engine.register_signal("CA")
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=30)
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=2.0,
        total_sell_volume_sol=3.0,
        buy_tx_count=8,
        sell_tx_count=4,
        unique_buy_wallets=8,
        unique_sell_wallets=4,
        whale_concentration_pct=18.0,
        wallet_diversity_score=0.85,
        honeypot_score=0.15,
        tx_velocity_per_sec=4.0,
    )

    decision = engine.evaluate("CA", snapshot, MomentumScore(0.84, "HIGH", "ENTRY", ["diverse buyers"], [], 0.5))

    assert decision.action == "WATCH"
    assert decision.reason == "ENTRY_BLOCK_SELL_VOLUME_PRESSURE"


def test_tier_a_recent_buy_pressure_overrides_stale_sell_pressure():
    engine = EntryDecisionEngine(EntryConfig(candidate_timeout_seconds=120))
    state = engine.register_signal("CA")
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=30)
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        total_buy_volume_sol=2.0,
        total_sell_volume_sol=3.0,
        buy_tx_count=8,
        sell_tx_count=4,
        unique_buy_wallets=8,
        unique_sell_wallets=4,
        recent_buy_tx_count=4,
        recent_sell_tx_count=1,
        recent_unique_buyers=4,
        recent_unique_sellers=1,
        recent_buy_sell_ratio=2.5,
        buy_pressure_score=0.78,
        buy_pressure_still_present=True,
        whale_concentration_pct=18.0,
        wallet_diversity_score=0.85,
        honeypot_score=0.15,
        tx_velocity_per_sec=4.0,
    )

    first = engine.evaluate("CA", snapshot, MomentumScore(0.84, "HIGH", "ENTRY", ["diverse buyers"], [], 0.5))
    second = engine.evaluate("CA", snapshot, MomentumScore(0.84, "HIGH", "ENTRY", ["diverse buyers"], [], 0.5))
    third = engine.evaluate("CA", snapshot, MomentumScore(0.84, "HIGH", "ENTRY", ["diverse buyers"], [], 0.5))

    assert first.reason == "TIER_A_WAITING_FOR_STABLE_CONFIRMATION"
    assert second.reason == "TIER_A_WAITING_FOR_STABLE_CONFIRMATION"
    assert third.action == "ENTRY"
