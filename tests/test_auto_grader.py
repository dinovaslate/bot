from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

from bot1_v3_latest.config import AutoGradingConfig
from bot1_v3_latest.database.ledger import Ledger
from bot1_v3_latest.database.schema import init_db
from bot1_v3_latest.models import Position
from bot1_v3_latest.scoring.auto_grader import Bot1AutoGrader, format_auto_grade_payload


class FakeBroadcaster:
    def __init__(self):
        self.alerts = []
        self.decisions = []
        self.edits = []

    async def send_alert(self, message: str) -> None:
        self.alerts.append(message)

    async def send_decision(self, payload: dict) -> None:
        self.decisions.append(payload)

    async def edit_message_text(self, chat_id: str, message_id: int, text: str, parse_mode=None):
        self.edits.append({
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode,
        })
        return {"ok": True}


class FakeDex:
    async def fetch_pair(self, ca: str):
        return None


async def _insert_decision(db_path, ca: str, decision: str) -> str:
    return await Ledger(str(db_path)).record_decision({
        "ca": ca,
        "tokenAddress": ca,
        "decision": decision,
        "phase": decision,
        "tier": "TIER_A" if decision == "ENTRY" else "DECLINE",
        "probability": 0.75 if decision == "ENTRY" else 0.001,
        "reason": "TEST_DECISION",
        "timestamp": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
    })


async def _insert_closed_position(
    db_path,
    ca: str,
    decision_id: str,
    final_pnl_pct: float,
    exit_reason: str = "TAKE_PROFIT",
) -> None:
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO positions
            (id, ca, decision_id, entry_time, entry_price, entry_size_usd, tier,
             peak_price, peak_pnl_pct, exit_time, exit_price, final_pnl_pct,
             exit_reason, partial_tps, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"pos-{decision_id}",
                ca,
                decision_id,
                (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
                1.0,
                8.0,
                "TIER_A",
                1.25,
                25.0,
                datetime.now(timezone.utc).isoformat(),
                1.0 + (final_pnl_pct / 100.0),
                final_pnl_pct,
                exit_reason,
                "[]",
                0.0,
            ),
        )
        await db.commit()


@pytest.mark.asyncio
async def test_auto_grader_entry_runner_is_tp(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CAENTRY1111111111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    await _insert_closed_position(db_path, ca, decision_id, 10.0)
    broadcaster = FakeBroadcaster()
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True),
        str(db_path),
        FakeDex(),
        broadcaster,
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.25, source="DEXSCREENER_AUTO_GRADER")
    await grader.record_price_observation(ca, 1.10, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["decision_id"] == decision_id
    assert grades[0]["classification"] == "TP"
    assert grades[0]["feedback_label"] == "Benar"
    assert grades[0]["score"] > 0
    assert not broadcaster.alerts
    assert broadcaster.decisions
    assert broadcaster.decisions[0]["phase"] == "AUTO_GRADE"
    assert broadcaster.decisions[0]["tokenAddress"] == ca
    assert "SYSTEM" not in broadcaster.decisions[0]["tokenAddress"]


@pytest.mark.asyncio
async def test_auto_grader_entry_break_even_or_better_is_tp(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CABREAKEVEN111111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    await _insert_closed_position(db_path, ca, decision_id, 0.1)
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.001, source="DEXSCREENER_AUTO_GRADER")
    await grader.record_price_observation(ca, 0.99, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["classification"] == "TP"


@pytest.mark.asyncio
async def test_auto_grader_entry_without_position_is_not_executed(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CANOPOSITION11111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 4.0, source="DEXSCREENER_AUTO_GRADER")
    await grader.record_price_observation(ca, 2.0, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["decision_id"] == decision_id
    assert grades[0]["classification"] == "NOT_EXECUTED"
    assert grades[0]["feedback_label"] == "Netral"
    assert grades[0]["score"] == 0
    assert grades[0]["peak_pnl_pct"] == 300.0
    assert "did not open a paper position" in grades[0]["reason"]


@pytest.mark.asyncio
async def test_auto_grader_waits_for_open_position(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CAOPENPOSITION111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO positions
            (id, ca, decision_id, entry_time, entry_price, entry_size_usd, tier,
             peak_price, peak_pnl_pct, exit_time, exit_price, final_pnl_pct,
             exit_reason, partial_tps, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "open-pos1",
                ca,
                decision_id,
                (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
                1.0,
                8.0,
                "TIER_A",
                1.20,
                20.0,
                None,
                None,
                None,
                None,
                "[]",
                1.0,
            ),
        )
        await db.commit()
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.2, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades == []
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM auto_grades")
        row = await cursor.fetchone()
    assert row == (0,)


@pytest.mark.asyncio
async def test_auto_grader_uses_closed_position_realized_pnl_for_entry(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CAPOSITIONFP111111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO positions
            (id, ca, decision_id, entry_time, entry_price, entry_size_usd, tier,
             peak_price, peak_pnl_pct, exit_time, exit_price, final_pnl_pct,
             exit_reason, partial_tps, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pos1",
                ca,
                decision_id,
                (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
                1.0,
                8.0,
                "TIER_A",
                1.10,
                10.0,
                datetime.now(timezone.utc).isoformat(),
                0.94,
                -6.0,
                "STOP_LOSS",
                "[]",
                0.0,
            ),
        )
        await db.commit()
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.10, source="DEXSCREENER_AUTO_GRADER")
    await grader.record_price_observation(ca, 0.95, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["classification"] == "FP"
    assert grades[0]["feedback_label"] == "Salah"
    assert grades[0]["pnl_pct"] == -6.0
    assert grades[0]["position_exit_reason"] == "STOP_LOSS"
    assert "closed STOP_LOSS" in grades[0]["reason"]


@pytest.mark.asyncio
async def test_auto_grader_matches_legacy_position_with_missing_decision_id(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CALEGACYPOSITION111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "ENTRY")
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO positions
            (id, ca, decision_id, entry_time, entry_price, entry_size_usd, tier,
             peak_price, peak_pnl_pct, exit_time, exit_price, final_pnl_pct,
             exit_reason, partial_tps, remaining_fraction)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-pos1",
                ca,
                None,
                (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(),
                1.0,
                8.0,
                "TIER_S",
                1.30,
                30.0,
                datetime.now(timezone.utc).isoformat(),
                1.15,
                15.0,
                "SOFT_EXIT",
                "[]",
                0.0,
            ),
        )
        await db.commit()
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.30, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["decision_id"] == decision_id
    assert grades[0]["classification"] == "TP"
    assert grades[0]["pnl_pct"] == 15.0
    assert "closed SOFT_EXIT" in grades[0]["reason"]


@pytest.mark.asyncio
async def test_ledger_preserves_decision_id_on_partial_position_update(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ledger = Ledger(str(db_path))
    position = Position(
        id="pos-preserve",
        ca="CAPRESERVE111111111111111111111111111111",
        entry_time=datetime.now(timezone.utc),
        entry_price=1.0,
        entry_size_usd=20.0,
        tier="TIER_S",
        peak_price=1.0,
    )

    await ledger.record_position_open(position, decision_id="decision-preserve")
    position.remaining_fraction = 0.85
    await ledger.record_position_open(position)

    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT decision_id, remaining_fraction FROM positions WHERE id = ?", (position.id,))
        row = await cursor.fetchone()

    assert row == ("decision-preserve", 0.85)


@pytest.mark.asyncio
async def test_auto_grader_decline_runner_is_fn(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CADECLINE111111111111111111111111111111111"
    await _insert_decision(db_path, ca, "DECLINE")
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.22, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["classification"] == "FN"
    assert grades[0]["feedback_label"] == "Salah"
    assert grades[0]["score"] < 0
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT classification, feedback_label FROM auto_grades")
        rows = await cursor.fetchall()
    assert rows == [("FN", "Salah")]


def test_auto_grade_payload_is_not_system_alert():
    payload = format_auto_grade_payload({
        "ca": "CA111111111111111111111111111111111111111",
        "decision": "ENTRY",
        "tier": "TIER_A",
        "classification": "TP",
        "feedback_label": "Benar",
        "score": 6,
        "score_scale": "-6..+6",
        "peak_pnl_pct": 120.0,
        "pnl_pct": 40.0,
        "min_pnl_pct": 0.0,
        "observations": 12,
        "reason": "ENTRY became a runner.",
    })

    assert payload["phase"] == "AUTO_GRADE"
    assert payload["tokenAddress"].startswith("CA111")
    assert payload["instrument"] == payload["tokenAddress"]
    assert "<b>" not in payload["analysisText"]
    assert "SYSTEM" not in payload["analysisText"]


@pytest.mark.asyncio
async def test_auto_grader_ignores_helius_tick_price_units(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CAUNITS1111111111111111111111111111111111"
    await _insert_decision(db_path, ca, "ENTRY")
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True, broadcast_grades=False),
        str(db_path),
        FakeDex(),
        FakeBroadcaster(),
    )
    await grader.record_price_observation(ca, 0.00005, source="HELIUS_DECISION_TICK")
    await grader.record_price_observation(ca, 0.0030, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 0.0033, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["entry_price"] == 0.0030
    assert 9.0 < grades[0]["peak_pnl_pct"] < 11.0


@pytest.mark.asyncio
async def test_auto_grader_edits_original_decision_message_when_metadata_exists(tmp_path):
    db_path = tmp_path / "bot.sqlite"
    init_db(str(db_path))
    ca = "CAEDIT11111111111111111111111111111111111"
    decision_id = await _insert_decision(db_path, ca, "DECLINE")
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO telegram_messages
            (decision_id, ca, phase, chat_id, message_id, provider, sent_at, message_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                ca,
                "DECLINE",
                "-5224056916",
                123,
                "old_bridge",
                datetime.now(timezone.utc).isoformat(),
                "BOT1 | DECLINE\nCA: CAEDIT11111111111111111111111111111111111",
            ),
        )
        await db.commit()
    broadcaster = FakeBroadcaster()
    grader = Bot1AutoGrader(
        AutoGradingConfig(min_outcome_age_seconds=1, grade_existing_decisions_on_start=True),
        str(db_path),
        FakeDex(),
        broadcaster,
    )
    await grader.record_price_observation(ca, 1.0, source="DEXSCREENER_DECISION_BASELINE")
    await grader.record_price_observation(ca, 1.30, source="DEXSCREENER_AUTO_GRADER")

    grades = await grader.grade_once()

    assert grades[0]["classification"] == "FN"
    assert broadcaster.edits
    assert broadcaster.edits[0]["message_id"] == 123
    assert "AUTO GRADE RESULT" in broadcaster.edits[0]["text"]
    assert "Classification: FN / Salah" in broadcaster.edits[0]["text"]
    assert not broadcaster.decisions
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT edit_status FROM telegram_messages WHERE decision_id = ?", (decision_id,))
        row = await cursor.fetchone()
    assert row == ("EDITED",)
