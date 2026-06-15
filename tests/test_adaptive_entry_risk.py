from bot1_v3_latest.config import AdaptiveEntryConfig, EntryConfig
from bot1_v3_latest.risk.adaptive_entry import AdaptiveEntryRiskManager


def test_adaptive_entry_starts_safe_with_no_results():
    manager = AdaptiveEntryRiskManager(EntryConfig(), AdaptiveEntryConfig())

    state = manager.evaluate([])
    entry = manager.entry_config_for(state)

    assert state.profile == "SAFE"
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.02
    assert entry.pending_entry_max_age_seconds == 20
    assert entry.tier_a_min_probability == 0.72


def test_adaptive_entry_moves_to_balanced_after_good_recent_results():
    manager = AdaptiveEntryRiskManager(EntryConfig(), AdaptiveEntryConfig())

    state = manager.evaluate([3.0, 1.0, -0.5, 2.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "BALANCED"
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.025
    assert entry.pending_entry_max_age_seconds == 25
    assert entry.tier_a_min_probability == 0.70


def test_adaptive_entry_caps_loose_to_balanced_by_default():
    manager = AdaptiveEntryRiskManager(EntryConfig(), AdaptiveEntryConfig())

    state = manager.evaluate([4.0, 3.0, 2.0, -1.0, 1.5, 2.5, 1.0, 2.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "BALANCED"
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.025
    assert entry.pending_entry_max_age_seconds == 25
    assert entry.tier_a_min_probability == 0.70


def test_adaptive_entry_can_move_to_loose_when_explicitly_allowed():
    manager = AdaptiveEntryRiskManager(EntryConfig(), AdaptiveEntryConfig(max_profile="LOOSE"))

    state = manager.evaluate([4.0, 3.0, 2.0, -1.0, 1.5, 2.5, 1.0, 2.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "LOOSE"
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.03
    assert entry.pending_entry_max_age_seconds == 30
    assert entry.tier_a_min_probability == 0.68


def test_adaptive_entry_forces_safe_after_loss_streak():
    manager = AdaptiveEntryRiskManager(EntryConfig(), AdaptiveEntryConfig())

    state = manager.evaluate([-2.0, -1.0, 4.0, 3.0, 2.0, 1.5, 1.0, 2.5])
    entry = manager.entry_config_for(state)

    assert state.profile == "SAFE"
    assert state.loss_streak == 2
    assert entry.pending_entry_min_probability == 0.72


def test_adaptive_entry_forced_safe_ignores_good_results_when_win_streak_unlock_disabled():
    manager = AdaptiveEntryRiskManager(
        EntryConfig(),
        AdaptiveEntryConfig(forced_profile="SAFE", forced_profile_win_streak_loosen_enabled=False),
    )

    state = manager.evaluate([4.0, 3.0, 2.0, -1.0, 1.5, 2.5, 1.0, 2.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "SAFE"
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.02
    assert entry.tier_a_size_usd == 0.0


def test_adaptive_entry_forced_safe_unlocks_balanced_after_win_streak():
    manager = AdaptiveEntryRiskManager(
        EntryConfig(),
        AdaptiveEntryConfig(forced_profile="SAFE", forced_profile_win_streak_loosen_enabled=True),
    )

    state = manager.evaluate([2.0, 1.0, -1.0, -1.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "BALANCED"
    assert state.win_streak == 2
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.025
    assert entry.tier_a_size_usd == 8.0


def test_adaptive_entry_forced_safe_unlocks_loose_after_longer_win_streak():
    manager = AdaptiveEntryRiskManager(
        EntryConfig(),
        AdaptiveEntryConfig(forced_profile="SAFE", forced_profile_win_streak_loosen_enabled=True, max_profile="LOOSE"),
    )

    state = manager.evaluate([2.0, 1.5, 1.0, 0.5, -1.0])
    entry = manager.entry_config_for(state)

    assert state.profile == "LOOSE"
    assert state.win_streak == 4
    assert entry.jupiter_entry_max_round_trip_loss_pct == 0.03
