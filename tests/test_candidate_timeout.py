from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

from bot1_v3_latest.config import BotConfig, EntryConfig, StorageConfig
from bot1_v3_latest.main import Bot1v3
from bot1_v3_latest.models import Transaction, TxType


class FakeBroadcaster:
    def __init__(self):
        self.decisions = []

    async def send_decision(self, payload):
        self.decisions.append(payload)


@pytest.mark.asyncio
async def test_candidate_without_ticks_gets_final_timeout_decline(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    bot = Bot1v3(BotConfig(
        storage=StorageConfig(sqlite_path=str(db_path)),
        entry=EntryConfig(candidate_timeout_seconds=1),
    ))
    fake = FakeBroadcaster()
    bot.broadcaster = fake

    state = bot.entry_engine.register_signal("CA111111111111111111111111111111111111111")
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=5)

    await bot.timeout_pending_candidates_once()

    assert "CA111111111111111111111111111111111111111" not in bot.entry_engine.candidates
    assert fake.decisions[0]["phase"] == "DECLINE"
    assert fake.decisions[0]["reasons"] == ["CANDIDATE_TIMEOUT_NO_TICK_CONFIRMATION"]
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT decision, reason FROM decisions")
        rows = await cursor.fetchall()
    assert rows == [("DECLINE", "CANDIDATE_TIMEOUT_NO_TICK_CONFIRMATION")]


@pytest.mark.asyncio
async def test_candidate_with_ticks_stays_in_rescue_lane_after_timeout(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    ca = "CA222222222222222222222222222222222222222"
    bot = Bot1v3(BotConfig(
        storage=StorageConfig(sqlite_path=str(db_path)),
        entry=EntryConfig(candidate_timeout_seconds=1, rescue_window_seconds=60),
    ))
    fake = FakeBroadcaster()
    bot.broadcaster = fake

    state = bot.entry_engine.register_signal(ca)
    state.first_seen = datetime.now(timezone.utc) - timedelta(seconds=5)
    bot.order_flow.add_transaction(Transaction(
        ca=ca,
        tx_hash="tx1",
        timestamp_us=int(datetime.now(timezone.utc).timestamp() * 1_000_000),
        sender="wallet1",
        tx_type=TxType.BUY,
        amount_in=1.0,
        amount_out=100.0,
        price=0.001,
        price_impact_pct=1.0,
    ))

    await bot.timeout_pending_candidates_once()

    assert ca in bot.entry_engine.candidates
    assert bot.entry_engine.candidates[ca].declined is True
    assert ca in bot.order_flow.buffers
    assert fake.decisions[0]["phase"] == "DECLINE"
    assert fake.decisions[0]["reasons"] == ["CANDIDATE_TIMEOUT_NO_ENTRY_CONFIRMATION"]


@pytest.mark.asyncio
async def test_soft_pending_entry_cancel_stays_in_strict_rescue_lane(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    ca = "CA333333333333333333333333333333333333333"
    bot = Bot1v3(BotConfig(
        storage=StorageConfig(sqlite_path=str(db_path)),
        entry=EntryConfig(strict_rescue_entry_enabled=True, rescue_window_seconds=60),
    ))
    fake = FakeBroadcaster()
    bot.broadcaster = fake
    state = bot.entry_engine.register_signal(ca)
    state.entered = True
    bot.pending_execution_entries[ca] = {
        "decision_id": "decision-1",
        "tier": "TIER_S",
        "probability": 0.91,
        "reason": "BAYESIAN_TIER_S_ENTRY",
        "size_usd": 20.0,
    }
    bot.order_flow.add_transaction(Transaction(
        ca=ca,
        tx_hash="tx1",
        timestamp_us=int(datetime.now(timezone.utc).timestamp() * 1_000_000),
        sender="wallet1",
        tx_type=TxType.BUY,
        amount_in=1.0,
        amount_out=100.0,
        price=0.001,
        price_impact_pct=1.0,
    ))

    await bot._cancel_pending_execution_entry(ca, "PENDING_ENTRY_TIER_S_DEGRADED", {"currentProbability": 0.71})

    assert ca not in bot.pending_execution_entries
    assert ca in bot.entry_engine.candidates
    assert state.entered is False
    assert state.declined is True
    assert state.decline_reason == "PENDING_ENTRY_TIER_S_DEGRADED"
    assert state.declined_at is not None
    assert fake.decisions[0]["phase"] == "DECLINE"
    assert fake.decisions[0]["reasons"] == ["PENDING_ENTRY_TIER_S_DEGRADED"]
