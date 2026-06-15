from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bot1_v3_latest.config import BotConfig, ExitConfig
from bot1_v3_latest.main import Bot1v3
from bot1_v3_latest.decision_engine.position_monitor import PositionMonitor
from bot1_v3_latest.models import ExitReason, MomentumScore, Position


def test_sell_pressure_exit_accepts_volume_dominance_with_fewer_sells():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(profit_grab_sell_volume_ratio=1.10))
    snapshot = SimpleNamespace(
        buy_tx_count=20,
        sell_tx_count=3,
        total_buy_volume_sol=10.0,
        total_sell_volume_sol=12.0,
    )

    assert bot._sell_pressure_exit(snapshot) is True


def test_sell_pressure_exit_rejects_tiny_single_sell_noise():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(profit_grab_sell_volume_ratio=1.10))
    snapshot = SimpleNamespace(
        buy_tx_count=20,
        sell_tx_count=1,
        total_buy_volume_sol=10.0,
        total_sell_volume_sol=11.2,
    )

    assert bot._sell_pressure_exit(snapshot) is False


def test_sell_pressure_exit_holds_when_recent_buy_pressure_absorbs():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(profit_grab_sell_volume_ratio=1.10))
    snapshot = SimpleNamespace(
        buy_tx_count=10,
        sell_tx_count=4,
        total_buy_volume_sol=10.0,
        total_sell_volume_sol=12.0,
        buy_pressure_still_present=True,
        buy_pressure_score=0.80,
        recent_buy_sell_ratio=3.0,
        recent_unique_buyers=5,
    )

    assert bot._sell_pressure_exit(snapshot) is False


def test_sell_pressure_exit_large_dump_overrides_buy_pressure_guard():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(profit_grab_sell_volume_ratio=1.10))
    snapshot = SimpleNamespace(
        buy_tx_count=10,
        sell_tx_count=5,
        total_buy_volume_sol=10.0,
        total_sell_volume_sol=20.0,
        buy_pressure_still_present=True,
        buy_pressure_score=0.80,
        recent_buy_sell_ratio=3.0,
        recent_unique_buyers=5,
    )

    assert bot._sell_pressure_exit(snapshot) is True


def test_jupiter_profit_exit_guard_skips_negative_soft_exit():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(jupiter_profit_exit_guard_enabled=True, jupiter_profit_exit_min_net_pnl_pct=0.0))

    assert bot._should_skip_profit_exit_after_jupiter_quote(ExitReason.SOFT_EXIT, -0.01) is True
    assert bot._should_skip_profit_exit_after_jupiter_quote(ExitReason.PARTIAL_TP, -0.01) is True
    assert bot._should_skip_profit_exit_after_jupiter_quote(ExitReason.STOP_LOSS, -0.01) is False
    assert bot._should_skip_profit_exit_after_jupiter_quote(ExitReason.SOFT_EXIT, 0.0) is False


def test_unconfirmed_stop_loss_above_threshold_is_skipped():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(stop_loss_pct=-0.03, jupiter_stop_loss_confirm_enabled=True))

    assert bot._should_skip_unconfirmed_stop_loss_after_jupiter_quote(ExitReason.STOP_LOSS, -0.02) is True
    assert bot._should_skip_unconfirmed_stop_loss_after_jupiter_quote(ExitReason.STOP_LOSS, -0.04) is False
    assert bot._should_skip_unconfirmed_stop_loss_after_jupiter_quote(ExitReason.SOFT_EXIT, -0.02) is False


def test_early_stop_loss_uses_executable_jupiter_severe_threshold():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(
        stop_loss_pct=-0.03,
        stop_loss_min_hold_seconds=8,
        stop_loss_severe_pct=-0.08,
        jupiter_stop_loss_min_hold_guard_enabled=True,
    ))
    position = Position(
        id="p1",
        ca="ca",
        entry_time=datetime.now(timezone.utc),
        entry_price=1.0,
        entry_size_usd=10.0,
        tier="TIER_S",
    )

    assert bot._should_skip_early_stop_loss_after_jupiter_quote(position, ExitReason.STOP_LOSS, -0.043) is True
    assert bot._should_skip_early_stop_loss_after_jupiter_quote(position, ExitReason.STOP_LOSS, -0.09) is False
    assert bot._should_skip_early_stop_loss_after_jupiter_quote(position, ExitReason.SOFT_EXIT, -0.043) is False


def test_direct_dex_price_outlier_is_ignored_for_position_monitor():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(direct_price_min_entry_ratio=0.10, direct_price_max_entry_ratio=10.0))
    position = Position(
        id="p1",
        ca="ca",
        entry_time=datetime.now(timezone.utc),
        entry_price=0.0005,
        entry_size_usd=10.0,
        tier="TIER_A",
    )

    assert bot._sanitize_position_monitor_price(position, 0.6238, "DEXSCREENER_CACHED") is None
    assert bot._sanitize_position_monitor_price(position, 0.00055, "DEXSCREENER_CACHED") == 0.00055
    assert bot._sanitize_position_monitor_price(position, 0.6238, "HELIUS_TICK_RELATIVE") == 0.6238


def test_unsettled_partial_tp_rollback_removes_marker():
    bot = object.__new__(Bot1v3)
    position = Position(
        id="p1",
        ca="ca",
        entry_time=datetime.now(timezone.utc),
        entry_price=1.0,
        entry_size_usd=10.0,
        tier="TIER_A",
        partial_tps_executed=[{"key": "tp_0.35"}, {"key": "tp_0.75"}],
    )

    bot._rollback_unsettled_partial_tp(position, "tp_0.35")

    assert position.partial_tps_executed == [{"key": "tp_0.75"}]


def test_relative_tick_price_converts_to_entry_price_units():
    bot = object.__new__(Bot1v3)
    position = Position(
        id="p1",
        ca="ca",
        entry_time=datetime.now(timezone.utc),
        entry_price=0.00003,
        entry_size_usd=10.0,
        tier="TIER_A",
        entry_execution={"entryTickPrice": 0.0000005},
    )

    converted = bot._position_usd_price_from_relative_tick(position, 0.0000004)

    assert round(converted, 12) == round(0.000024, 12)


@pytest.mark.asyncio
async def test_exit_quote_unavailable_defers_without_system_error():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(exit=ExitConfig(profit_grab_min_pnl_pct=0.01))
    position = Position(
        id="p1",
        ca="ca",
        entry_time=datetime.now(timezone.utc),
        entry_price=1.0,
        entry_size_usd=10.0,
        tier="TIER_A",
        token_amount=10.0,
    )
    bot.paper = SimpleNamespace(positions={"p1": position})
    bot.position_monitor = PositionMonitor(bot.config.exit)
    bot.position_monitor.add_position(position)
    bot.pending_exit_quote_failures = {}
    bot.exits_in_progress = set()
    bot.consecutive_profitable_exits = 0
    bot.order_flow = SimpleNamespace(get_snapshot=lambda ca: SimpleNamespace(
        buy_tx_count=2,
        sell_tx_count=0,
        total_buy_volume_sol=1.0,
        total_sell_volume_sol=0.0,
    ))
    bot.scorer = SimpleNamespace(score=lambda snapshot: MomentumScore(
        probability=0.1,
        confidence="LOW",
        recommendation="EXIT",
        signals_for=[],
        signals_against=[],
        evidence_strength=0.0,
    ))
    bot.broadcaster = SimpleNamespace(errors=[], send_error=lambda payload: _record_error(bot, payload))

    async def no_exit_quote(position, fraction):
        return None

    bot._resolve_jupiter_paper_exit = no_exit_quote

    await bot._update_positions_for_ca("ca", 1.02, "TEST")

    assert "p1" in bot.paper.positions
    assert bot.broadcaster.errors == []
    assert bot.pending_exit_quote_failures["p1"]["count"] == 1


async def _record_error(bot, payload):
    bot.broadcaster.errors.append(payload)
