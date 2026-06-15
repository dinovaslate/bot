from datetime import datetime, timezone, timedelta

from bot1_v3_latest.config import ExitConfig, PartialTakeProfitRule
from bot1_v3_latest.decision_engine.position_monitor import PositionMonitor
from bot1_v3_latest.models import ExitReason, MomentumScore, Position


def position(entry_price=1.0):
    return Position(id="p1", ca="ca", entry_time=datetime.now(timezone.utc), entry_price=entry_price, entry_size_usd=10, tier="TIER_S", peak_price=entry_price)


def test_partial_tp_at_35_pct():
    monitor = PositionMonitor(ExitConfig(profit_grab_enabled=False, partial_take_profits=[PartialTakeProfitRule(0.35, 0.25)]))
    p = position()
    monitor.add_position(p)
    signal = monitor.on_price_update("p1", 1.35)
    assert signal.reason == ExitReason.PARTIAL_TP
    assert signal.fraction_to_sell == 0.25


def test_stop_loss_at_minus_6_pct():
    monitor = PositionMonitor(ExitConfig(stop_loss_pct=-0.06, stop_loss_min_hold_seconds=0))
    monitor.add_position(position())
    signal = monitor.on_price_update("p1", 0.94)
    assert signal.reason == ExitReason.STOP_LOSS


def test_stop_loss_min_hold_ignores_normal_early_noise():
    monitor = PositionMonitor(ExitConfig(stop_loss_pct=-0.03, stop_loss_min_hold_seconds=8, stop_loss_severe_pct=-0.08))
    monitor.add_position(position())

    signal = monitor.on_price_update("p1", 0.96)

    assert signal is None


def test_severe_stop_loss_bypasses_min_hold():
    monitor = PositionMonitor(ExitConfig(stop_loss_pct=-0.03, stop_loss_min_hold_seconds=8, stop_loss_severe_pct=-0.08))
    monitor.add_position(position())

    signal = monitor.on_price_update("p1", 0.90)

    assert signal.reason == ExitReason.STOP_LOSS


def test_soft_exit_on_momentum_drop():
    monitor = PositionMonitor(ExitConfig(soft_exit_probability=0.40, soft_exit_min_pnl_pct=0.30, partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.2, "LOW", "DECLINE", [], [], 1)
    signal = monitor.on_price_update("p1", 1.35, score)
    assert signal.reason == ExitReason.SOFT_EXIT


def test_no_profit_grab_at_17_pct():
    monitor = PositionMonitor(ExitConfig(profit_grab_min_pnl_pct=0.30, partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)
    signal = monitor.on_price_update("p1", 1.17, score, sell_pressure_exit=True)
    assert signal is None


def test_default_profit_grab_does_not_exit_at_breakeven():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)
    signal = monitor.on_price_update("p1", 1.0, score, sell_pressure_exit=True)
    assert signal is None


def test_default_profit_grab_holds_positive_pnl_without_pressure():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)
    signal = monitor.on_price_update("p1", 1.05, score, sell_pressure_exit=False)
    assert signal is None


def test_default_profit_grab_after_five_pct_on_sell_pressure():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)
    signal = monitor.on_price_update("p1", 1.05, score, sell_pressure_exit=True)
    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "SELL_PRESSURE_PROFIT_GRAB"
    assert signal.fraction_to_sell == 1.0


def test_profit_grab_can_ignore_exit_pressure_when_configured():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[], profit_grab_requires_exit_pressure=False))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    signal = monitor.on_price_update("p1", 1.05, score, sell_pressure_exit=False)
    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "IMMEDIATE_PROFIT_GRAB"


def test_trailing_profit_protect_after_peak_giveback():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.14, score, sell_pressure_exit=False) is None
    signal = monitor.on_price_update("p1", 1.07, score, sell_pressure_exit=False)

    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "TRAILING_PROFIT_PROTECT"


def test_moonshot_protect_sells_small_fraction_before_full_profit_grab():
    monitor = PositionMonitor(ExitConfig(moonshot_mode_enabled=True, partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    signal = monitor.on_price_update("p1", 1.15, score, sell_pressure_exit=True)

    assert signal.reason == ExitReason.PARTIAL_TP
    assert signal.fraction_to_sell == 0.20
    assert signal.note == "moonshot_protect_0.15"


def test_moonshot_breakeven_lock_exits_remaining_after_protect():
    monitor = PositionMonitor(ExitConfig(moonshot_mode_enabled=True, partial_take_profits=[]))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.16, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.80
    signal = monitor.on_price_update("p1", 1.005, score)

    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "MOONSHOT_BREAKEVEN_LOCK"
    assert signal.fraction_to_sell == 0.80


def test_moonshot_runner_trailing_uses_wide_drawdown():
    monitor = PositionMonitor(ExitConfig(moonshot_mode_enabled=True, partial_take_profits=[]))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.16, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.80
    assert monitor.on_price_update("p1", 1.60, score) is None
    assert monitor.on_price_update("p1", 1.30, score) is None
    signal = monitor.on_price_update("p1", 1.19, score)

    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "MOONSHOT_RUNNER_TRAIL"


def test_moonshot_big_runner_trailing_allows_wider_giveback():
    monitor = PositionMonitor(ExitConfig(moonshot_mode_enabled=True, partial_take_profits=[]))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.16, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.80
    assert monitor.on_price_update("p1", 2.20, score) is None
    assert monitor.on_price_update("p1", 1.55, score) is None
    signal = monitor.on_price_update("p1", 1.30, score)

    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "MOONSHOT_BIG_RUNNER_TRAIL"


def test_aggressive_moonshot_ignores_sell_pressure_after_protect_when_disabled():
    monitor = PositionMonitor(ExitConfig(
        moonshot_mode_enabled=True,
        moonshot_protect_trigger_pct=0.20,
        moonshot_protect_sell_fraction=0.15,
        moonshot_breakeven_lock_enabled=False,
        moonshot_sell_pressure_exit_enabled=False,
        moonshot_momentum_exit_enabled=False,
        moonshot_runner_min_peak_pct=0.75,
        moonshot_runner_trailing_drawdown_pct=0.45,
        partial_take_profits=[],
    ))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.1, "LOW", "DECLINE", [], [], 1)

    assert monitor.on_price_update("p1", 1.21, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.85
    signal = monitor.on_price_update("p1", 1.10, score, sell_pressure_exit=True)

    assert signal is None


def test_aggressive_moonshot_runner_trailing_waits_for_deep_giveback():
    monitor = PositionMonitor(ExitConfig(
        moonshot_mode_enabled=True,
        moonshot_protect_trigger_pct=0.20,
        moonshot_protect_sell_fraction=0.15,
        moonshot_breakeven_lock_enabled=False,
        moonshot_sell_pressure_exit_enabled=False,
        moonshot_momentum_exit_enabled=False,
        moonshot_runner_min_peak_pct=0.75,
        moonshot_runner_trailing_drawdown_pct=0.45,
        moonshot_big_runner_min_peak_pct=2.00,
        moonshot_big_runner_trailing_drawdown_pct=0.60,
        moonshot_min_current_pnl_pct=0.10,
        partial_take_profits=[],
    ))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.21, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.85
    assert monitor.on_price_update("p1", 2.02, score) is None
    assert monitor.on_price_update("p1", 1.20, score) is None
    signal = monitor.on_price_update("p1", 1.10, score)

    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "MOONSHOT_RUNNER_TRAIL"


def test_moonshot_protected_ignores_generic_momentum_soft_exit():
    monitor = PositionMonitor(ExitConfig(
        moonshot_mode_enabled=True,
        moonshot_protect_trigger_pct=0.20,
        moonshot_protect_sell_fraction=0.15,
        moonshot_breakeven_lock_enabled=False,
        moonshot_sell_pressure_exit_enabled=False,
        moonshot_momentum_exit_enabled=False,
        soft_exit_min_pnl_pct=0.30,
        soft_exit_probability=0.40,
        partial_take_profits=[],
    ))
    p = position()
    monitor.add_position(p)
    weak_score = MomentumScore(0.1, "LOW", "DECLINE", [], [], 1)

    assert monitor.on_price_update("p1", 1.21, weak_score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.85
    signal = monitor.on_price_update("p1", 1.35, weak_score)

    assert signal is None


def test_moonshot_protected_uses_longer_timeout():
    monitor = PositionMonitor(ExitConfig(
        moonshot_mode_enabled=True,
        timeout_minutes=10,
        moonshot_protected_timeout_minutes=60,
        moonshot_protect_trigger_pct=0.20,
        moonshot_breakeven_lock_enabled=False,
        partial_take_profits=[],
    ))
    p = position()
    monitor.add_position(p)
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    assert monitor.on_price_update("p1", 1.21, score).reason == ExitReason.PARTIAL_TP
    p.remaining_fraction = 0.85
    p.entry_time = datetime.now(timezone.utc) - timedelta(minutes=30)

    assert monitor.on_price_update("p1", 1.25, score) is None

    p.entry_time = datetime.now(timezone.utc) - timedelta(minutes=61)
    signal = monitor.on_price_update("p1", 1.25, score)

    assert signal.reason == ExitReason.TIMEOUT
    assert signal.note == "TIMEOUT_EXIT"


def test_dynamic_profit_grab_override_waits_for_higher_profit():
    monitor = PositionMonitor(ExitConfig(partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)

    early = monitor.on_price_update("p1", 1.02, score, sell_pressure_exit=True, profit_grab_min_pnl_pct=0.03)
    assert early is None

    signal = monitor.on_price_update("p1", 1.031, score, sell_pressure_exit=True, profit_grab_min_pnl_pct=0.03)
    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "SELL_PRESSURE_PROFIT_GRAB"


def test_profit_grab_after_large_win_on_sell_pressure():
    monitor = PositionMonitor(ExitConfig(profit_grab_min_pnl_pct=0.30, partial_take_profits=[]))
    monitor.add_position(position())
    score = MomentumScore(0.9, "HIGH", "ENTRY", [], [], 1)
    signal = monitor.on_price_update("p1", 1.35, score, sell_pressure_exit=True)
    assert signal.reason == ExitReason.SOFT_EXIT
    assert signal.note == "SELL_PRESSURE_PROFIT_GRAB"
    assert signal.fraction_to_sell == 1.0


def test_timeout_at_10_minutes():
    monitor = PositionMonitor(ExitConfig(timeout_minutes=10, partial_take_profits=[]))
    p = position()
    p.entry_time = datetime.now(timezone.utc) - timedelta(minutes=11)
    monitor.add_position(p)
    signal = monitor.on_price_update("p1", 1.0)
    assert signal.reason == ExitReason.TIMEOUT
