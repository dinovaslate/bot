import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from bot1_v3_latest.config import AdaptiveEntryConfig, BotConfig, StorageConfig
from bot1_v3_latest.data_ingestion.telegram_listener import SUPPORTED_COMMANDS
from bot1_v3_latest.database.schema import init_db
from bot1_v3_latest.database.shared_equity import SharedPaperEquityLedger
from bot1_v3_latest.main import Bot1v3
from bot1_v3_latest.risk.adaptive_entry import AdaptiveEntryState


class _Listener:
    connected = True


class _Websocket:
    connected = True
    callbacks = {"CA111": object()}


class _Paper:
    positions = {}


def test_review_command_is_supported():
    assert "/review" in SUPPORTED_COMMANDS


@pytest.mark.asyncio
async def test_review_report_includes_today_pnl_and_slippage_note(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    shared_path = tmp_path / "shared.sqlite"
    init_db(str(db_path))
    now = datetime.now(timezone.utc)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO positions
            (id, ca, entry_time, entry_price, entry_size_usd, tier,
             exit_time, exit_price, final_pnl_pct, exit_reason, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "p1",
                "So11111111111111111111111111111111111111112",
                (now - timedelta(minutes=5)).isoformat(),
                1.0,
                20.0,
                "TIER_S",
                now.isoformat(),
                1.10,
                10.0,
                "SOFT_EXIT",
                0.0,
            ),
        )
        conn.execute(
            """
            INSERT INTO positions
            (id, ca, entry_time, entry_price, entry_size_usd, tier,
             exit_time, exit_price, final_pnl_pct, exit_reason, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "p2",
                "Bp11111111111111111111111111111111111111111",
                (now - timedelta(minutes=3)).isoformat(),
                1.0,
                20.0,
                "TIER_S",
                (now - timedelta(minutes=1)).isoformat(),
                0.95,
                -5.0,
                "STOP_LOSS",
                0.0,
            ),
        )
        conn.commit()

    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(storage=StorageConfig(sqlite_path=str(db_path), shared_equity_path=str(shared_path)))
    bot.shared_equity = SharedPaperEquityLedger(str(shared_path))
    bot.listener = _Listener()
    bot.websocket = _Websocket()
    bot.paper = _Paper()
    bot.pending_execution_entries = {}
    bot.adaptive_entry_state = AdaptiveEntryState("SAFE", 2, 50.0, 2.5, 2.0, 1, 0)
    bot.consecutive_profitable_exits = 0

    text = await bot.build_review_report()

    assert "BOT1 PAPER REVIEW" in text
    assert "PnL source: Jupiter executable paper quotes incl. configured slippage" in text
    assert "Realized PnL: $1.00" in text
    assert "Trades: 2 (1W / 1L)" in text
    assert "Shared equity: $1000.00" in text
    assert "Open positions: 0" in text


def _insert_closed_position(conn, position_id: str, pnl_pct: float, exit_time: datetime) -> None:
    conn.execute(
        """
        INSERT INTO positions
        (id, ca, entry_time, entry_price, entry_size_usd, tier,
         exit_time, exit_price, final_pnl_pct, exit_reason, remaining_fraction)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            position_id,
            f"So1111111111111111111111111111111111111{position_id[-2:]}",
            (exit_time - timedelta(minutes=1)).isoformat(),
            1.0,
            20.0,
            "TIER_S",
            exit_time.isoformat(),
            1.0,
            pnl_pct,
            "STOP_LOSS" if pnl_pct <= 0 else "SOFT_EXIT",
            0.0,
        ),
    )


@pytest.mark.asyncio
async def test_loss_streak_entry_pause_activates_after_two_recent_losses(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    init_db(str(db_path))
    now = datetime.now(timezone.utc)
    with sqlite3.connect(db_path) as conn:
        _insert_closed_position(conn, "p01", -4.0, now)
        _insert_closed_position(conn, "p02", -3.0, now - timedelta(minutes=2))
        _insert_closed_position(conn, "p03", 10.0, now - timedelta(minutes=5))
        conn.commit()

    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(
        storage=StorageConfig(sqlite_path=str(db_path)),
        adaptive_entry=AdaptiveEntryConfig(loss_streak_entry_pause_after_losses=2, loss_streak_entry_pause_minutes=45),
    )
    bot.entry_pause_until_ts = 0.0
    bot.entry_pause_reason = ""
    bot.entry_pause_loss_streak = 0

    await bot.refresh_loss_streak_entry_pause_state()

    assert bot.entry_pause_loss_streak == 2
    assert bot._entry_pause_reason().startswith("LOSS_STREAK_CIRCUIT_BREAKER_")


@pytest.mark.asyncio
async def test_loss_streak_entry_pause_stays_off_after_latest_win(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    init_db(str(db_path))
    now = datetime.now(timezone.utc)
    with sqlite3.connect(db_path) as conn:
        _insert_closed_position(conn, "p01", 3.0, now)
        _insert_closed_position(conn, "p02", -4.0, now - timedelta(minutes=2))
        _insert_closed_position(conn, "p03", -3.0, now - timedelta(minutes=5))
        conn.commit()

    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(
        storage=StorageConfig(sqlite_path=str(db_path)),
        adaptive_entry=AdaptiveEntryConfig(loss_streak_entry_pause_after_losses=2, loss_streak_entry_pause_minutes=45),
    )
    bot.entry_pause_until_ts = 0.0
    bot.entry_pause_reason = ""
    bot.entry_pause_loss_streak = 0

    await bot.refresh_loss_streak_entry_pause_state()

    assert bot.entry_pause_loss_streak == 0
    assert bot._entry_pause_reason() is None
