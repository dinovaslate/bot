from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import html
import json
import logging
import uuid

import aiosqlite

from bot1_v3_latest.config import AutoGradingConfig
from bot1_v3_latest.data_ingestion.dexscreener_fetcher import DexScreenerFetcher
from bot1_v3_latest.data_ingestion.telegram_broadcaster import TelegramBroadcasterAdapter

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GradeTarget:
    decision_id: str
    ca: str
    decision: str
    tier: str | None
    timestamp: datetime
    probability: float
    reason: str | None


@dataclass(frozen=True)
class PriceObservation:
    observed_at: datetime
    price: float
    liquidity_usd: float
    market_cap_usd: float
    source: str


@dataclass(frozen=True)
class PositionOutcome:
    exit_time: datetime
    exit_price: float
    final_pnl_pct: float
    exit_reason: str


class Bot1AutoGrader:
    """Auto-grades Bot1 v3 confirmation ENTRY/DECLINE decisions from forward prices."""

    def __init__(
        self,
        config: AutoGradingConfig,
        db_path: str,
        dex: DexScreenerFetcher,
        broadcaster: TelegramBroadcasterAdapter,
    ) -> None:
        self.config = config
        self.db_path = db_path
        self.dex = dex
        self.broadcaster = broadcaster
        self.started_at = datetime.now(timezone.utc)
        self.running = True

    async def observation_loop(self) -> None:
        while self.running:
            try:
                await self.collect_observations_once()
            except Exception:
                logger.exception("Auto-grader observation loop failed")
            await _sleep(self.config.observation_interval_seconds)

    async def grade_loop(self) -> None:
        while self.running:
            try:
                await self.grade_once()
            except Exception:
                logger.exception("Auto-grader grade loop failed")
            await _sleep(self.config.cycle_interval_seconds)

    async def collect_observations_once(self) -> int:
        if not self.config.enabled:
            return 0
        targets = await self._load_ungraded_targets(include_waiting=True)
        recorded = 0
        for target in targets:
            if not self._should_collect_for_target(target):
                continue
            if not await self._observation_due(target.ca):
                continue
            try:
                pair = await self.dex.fetch_pair(target.ca)
            except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
                logger.warning("Auto-grader DexScreener observation failed for %s: %s", target.ca, exc)
                continue
            if pair is None or pair.price_usd <= 0:
                continue
            await self.record_price_observation(
                target.ca,
                pair.price_usd,
                pair.liquidity_usd,
                pair.market_cap_usd,
                "DEXSCREENER_AUTO_GRADER",
            )
            recorded += 1
        return recorded

    async def grade_once(self) -> list[dict]:
        if not self.config.enabled:
            return []
        now = datetime.now(timezone.utc)
        graded: list[dict] = []
        for target in await self._load_ungraded_targets(include_waiting=False):
            age = (now - target.timestamp).total_seconds()
            if age < self.config.min_outcome_age_seconds:
                continue
            observations = await self._load_observations(target.ca, target.timestamp)
            if not observations:
                logger.info("Auto-grader waiting for priced observations: %s", target.ca)
                continue
            position_outcome = await self._load_position_outcome(target)
            if target.decision == "ENTRY" and position_outcome is None and await self._has_position(target):
                logger.info("Auto-grader waiting for closed paper position: %s", target.ca)
                continue
            grade = self._grade_target(target, observations, now, position_outcome)
            await self._record_grade(grade)
            graded.append(grade)
            logger.info(
                "Auto-graded %s decision=%s classification=%s score=%s peak=%.2f%%",
                target.ca,
                target.decision,
                grade["classification"],
                grade["score"],
                grade["peak_pnl_pct"],
            )
        if graded and self.config.broadcast_grades:
            for grade in graded[: max(1, self.config.max_broadcast_grades_per_cycle)]:
                edited = await self._edit_source_decision_message(grade)
                if not edited:
                    await self.broadcaster.send_decision(format_auto_grade_payload(grade))
        return graded

    async def record_price_observation(
        self,
        ca: str,
        price: float,
        liquidity_usd: float = 0.0,
        market_cap_usd: float = 0.0,
        source: str = "BOT1_AUTO_GRADER",
    ) -> None:
        if price <= 0:
            return
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO price_observations
                (ca, observed_at, price, liquidity_usd, market_cap_usd, source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ca,
                    datetime.now(timezone.utc).isoformat(),
                    float(price),
                    float(liquidity_usd or 0.0),
                    float(market_cap_usd or 0.0),
                    source,
                ),
            )
            await db.commit()

    async def _load_ungraded_targets(self, include_waiting: bool) -> list[GradeTarget]:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max(1, self.config.max_tracking_age_seconds))
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT d.id, d.ca, d.decision, d.tier, d.timestamp, d.probability, d.reason
                FROM decisions d
                LEFT JOIN auto_grades g ON g.decision_id = d.id
                WHERE g.decision_id IS NULL
                  AND d.decision IN ('ENTRY', 'DECLINE')
                  AND d.ca IS NOT NULL
                ORDER BY d.timestamp DESC
                LIMIT ?
                """,
                (max(1, self.config.max_records_per_cycle),),
            )
            rows = await cursor.fetchall()
        targets: list[GradeTarget] = []
        for row in rows:
            timestamp = _parse_dt(row[4])
            if timestamp is None:
                continue
            if timestamp < cutoff:
                continue
            if (
                not self.config.grade_existing_decisions_on_start
                and timestamp < self.started_at
                and not await self._has_observations(row[1], timestamp)
            ):
                continue
            if not include_waiting and row[2] not in {"ENTRY", "DECLINE"}:
                continue
            targets.append(GradeTarget(row[0], row[1], row[2], row[3], timestamp, float(row[5] or 0.0), row[6]))
        return targets

    def _should_collect_for_target(self, target: GradeTarget) -> bool:
        now = datetime.now(timezone.utc)
        if target.timestamp > now:
            return False
        age = (now - target.timestamp).total_seconds()
        return 0 <= age <= self.config.max_tracking_age_seconds

    async def _observation_due(self, ca: str) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("SELECT MAX(observed_at) FROM price_observations WHERE ca = ?", (ca,))
            row = await cursor.fetchone()
        last = _parse_dt(row[0] if row else None)
        if last is None:
            return True
        return (datetime.now(timezone.utc) - last).total_seconds() >= self.config.observation_interval_seconds

    async def _has_observations(self, ca: str, since: datetime) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT 1 FROM price_observations WHERE ca = ? AND observed_at >= ? LIMIT 1",
                (ca, (since - timedelta(seconds=15)).isoformat()),
            )
            row = await cursor.fetchone()
        return row is not None

    async def _load_observations(self, ca: str, since: datetime) -> list[PriceObservation]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT observed_at, price, liquidity_usd, market_cap_usd, source
                FROM price_observations
                WHERE ca = ? AND observed_at >= ?
                ORDER BY observed_at ASC
                """,
                (ca, (since - timedelta(seconds=15)).isoformat()),
            )
            rows = await cursor.fetchall()
        observations: list[PriceObservation] = []
        for row in rows:
            observed_at = _parse_dt(row[0])
            price = float(row[1] or 0.0)
            if observed_at is None or price <= 0:
                continue
            if not _is_usd_price_source(row[4] or ""):
                continue
            observations.append(PriceObservation(observed_at, price, float(row[2] or 0.0), float(row[3] or 0.0), row[4] or "UNKNOWN"))
        return observations

    async def _load_position_outcome(self, target: GradeTarget) -> PositionOutcome | None:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT entry_time, exit_time, exit_price, final_pnl_pct, exit_reason
                FROM positions
                WHERE decision_id = ?
                  AND exit_time IS NOT NULL
                  AND final_pnl_pct IS NOT NULL
                ORDER BY exit_time DESC
                LIMIT 1
                """,
                (target.decision_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await db.execute(
                    """
                    SELECT entry_time, exit_time, exit_price, final_pnl_pct, exit_reason
                    FROM positions
                    WHERE ca = ?
                      AND (decision_id IS NULL OR decision_id = '')
                      AND exit_time IS NOT NULL
                      AND final_pnl_pct IS NOT NULL
                    ORDER BY entry_time ASC
                    """,
                    (target.ca,),
                )
                row = self._nearest_position_row(await cursor.fetchall(), target.timestamp)
        if row is None:
            return None
        exit_time = _parse_dt(row[1])
        if exit_time is None:
            return None
        return PositionOutcome(exit_time, float(row[2] or 0.0), float(row[3] or 0.0), str(row[4] or "UNKNOWN"))

    async def _has_position(self, target: GradeTarget) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT 1 FROM positions WHERE decision_id = ? LIMIT 1",
                (target.decision_id,),
            )
            row = await cursor.fetchone()
            if row is not None:
                return True
            cursor = await db.execute(
                """
                SELECT entry_time
                FROM positions
                WHERE ca = ?
                  AND (decision_id IS NULL OR decision_id = '')
                """,
                (target.ca,),
            )
            rows = await cursor.fetchall()
        return self._nearest_position_row(rows, target.timestamp) is not None

    @staticmethod
    def _nearest_position_row(rows: list, decision_ts: datetime):
        best = None
        best_delta = None
        for row in rows:
            entry_time = _parse_dt(row[0])
            if entry_time is None:
                continue
            delta = (entry_time - decision_ts).total_seconds()
            if delta < -5 or delta > 120:
                continue
            abs_delta = abs(delta)
            if best_delta is None or abs_delta < best_delta:
                best = row
                best_delta = abs_delta
        return best

    def _grade_target(
        self,
        target: GradeTarget,
        observations: list[PriceObservation],
        graded_at: datetime,
        position_outcome: PositionOutcome | None = None,
    ) -> dict:
        entry = observations[0]
        final = observations[-1]
        peak = max(observations, key=lambda item: item.price)
        trough = min(observations, key=lambda item: item.price)
        entry_price = entry.price
        pnl_pct = _pct_change(entry_price, final.price)
        peak_pnl_pct = _pct_change(entry_price, peak.price)
        min_pnl_pct = _pct_change(entry_price, trough.price)
        final_price = final.price
        decision_accepted = target.decision == "ENTRY"
        if decision_accepted:
            if position_outcome is not None:
                pnl_pct = position_outcome.final_pnl_pct
                final_price = position_outcome.exit_price
                profitable = position_outcome.final_pnl_pct >= self.config.entry_success_peak_pct
                classification = "TP" if profitable else "FP"
            else:
                classification = "NOT_EXECUTED"
        else:
            profitable = peak_pnl_pct >= self.config.decline_false_negative_peak_pct
            classification = "FN" if profitable else "TN"
        feedback_positive = classification in {"TP", "TN"}
        feedback_label = _feedback_label(classification)
        score = _score_outcome(classification, pnl_pct, peak_pnl_pct, min_pnl_pct)
        reason = _grade_reason(target, classification, pnl_pct, peak_pnl_pct)
        if decision_accepted and position_outcome is not None:
            reason = (
                f"ENTRY paper position closed {position_outcome.exit_reason}; "
                f"realized {pnl_pct:+.1f}%, observed peak {peak_pnl_pct:+.1f}%."
            )
        return {
            "id": uuid.uuid4().hex,
            "decision_id": target.decision_id,
            "ca": target.ca,
            "decision": target.decision,
            "tier": target.tier,
            "decision_timestamp": target.timestamp.isoformat(),
            "graded_at": graded_at.isoformat(),
            "classification": classification,
            "feedback_positive": feedback_positive,
            "feedback_label": feedback_label,
            "score": score,
            "score_scale": "-6..+6",
            "entry_price": entry_price,
            "final_price": final_price,
            "peak_price": peak.price,
            "min_price": trough.price,
            "pnl_pct": round(pnl_pct, 6),
            "peak_pnl_pct": round(peak_pnl_pct, 6),
            "min_pnl_pct": round(min_pnl_pct, 6),
            "observations": len(observations),
            "outcome_window_seconds": int((final.observed_at - target.timestamp).total_seconds()),
            "reason": reason,
            "source": "BOT1_AUTO_GRADER",
            "run_mode": "PAPER_ONLY_CONFIRMATION",
            "live_execution_enabled": False,
            "position_exit_reason": position_outcome.exit_reason if position_outcome else None,
            "position_exit_time": position_outcome.exit_time.isoformat() if position_outcome else None,
        }

    async def _record_grade(self, grade: dict) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO auto_grades
                (id, decision_id, ca, decision, tier, decision_timestamp, graded_at,
                 classification, feedback_positive, feedback_label, score, entry_price,
                 final_price, peak_price, min_price, pnl_pct, peak_pnl_pct, min_pnl_pct,
                 outcome_window_seconds, reason, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grade["id"],
                    grade["decision_id"],
                    grade["ca"],
                    grade["decision"],
                    grade.get("tier"),
                    grade["decision_timestamp"],
                    grade["graded_at"],
                    grade["classification"],
                    1 if grade["feedback_positive"] else 0,
                    grade["feedback_label"],
                    grade["score"],
                    grade["entry_price"],
                    grade["final_price"],
                    grade["peak_price"],
                    grade["min_price"],
                    grade["pnl_pct"],
                    grade["peak_pnl_pct"],
                    grade["min_pnl_pct"],
                    grade["outcome_window_seconds"],
                    grade["reason"],
                    json.dumps(grade, sort_keys=True),
                ),
            )
            await db.commit()

    async def _edit_source_decision_message(self, grade: dict) -> bool:
        edit = getattr(self.broadcaster, "edit_message_text", None)
        if edit is None:
            return False
        message = await self._load_source_decision_message(str(grade["decision_id"]))
        if message is None:
            return False
        edit_text = format_auto_grade_edit_text(message.get("message_text") or "", grade, message.get("parse_mode"))
        try:
            await edit(message["chat_id"], int(message["message_id"]), edit_text, parse_mode=message.get("parse_mode"))
        except (RuntimeError, ValueError, TypeError) as exc:
            logger.warning("Auto-grader Telegram edit failed for %s: %s", grade["ca"], exc)
            await self._mark_source_decision_message_edited(message, "EDIT_FAILED", edit_text, str(exc))
            return False
        await self._mark_source_decision_message_edited(message, "EDITED", edit_text, None)
        return True

    async def _load_source_decision_message(self, decision_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, decision_id, ca, phase, chat_id, message_id, parse_mode, message_text
                FROM telegram_messages
                WHERE decision_id = ?
                  AND message_id IS NOT NULL
                  AND chat_id IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (decision_id,),
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "decision_id": row[1],
            "ca": row[2],
            "phase": row[3],
            "chat_id": row[4],
            "message_id": row[5],
            "parse_mode": row[6],
            "message_text": row[7],
        }

    async def _mark_source_decision_message_edited(self, message: dict, status: str, edit_text: str, error: str | None) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE telegram_messages
                SET edited_at = ?, edit_status = ?, edit_error = ?, edit_text = ?
                WHERE id = ?
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    status,
                    error,
                    edit_text,
                    message["id"],
                ),
            )
            await db.commit()


def format_auto_grade_message(grade: dict) -> str:
    classification = html.escape(str(grade["classification"]))
    label = html.escape(str(grade["feedback_label"]))
    ca = html.escape(str(grade["ca"]))
    decision = html.escape(str(grade["decision"]))
    reason = html.escape(str(grade["reason"]))
    return "\n".join([
        "<b>🧠 BOT1 AUTO GRADE</b>",
        f"CA: <code>{ca}</code>",
        f"Decision: <b>{decision}</b>",
        f"Classification: <b>{classification}</b> / {label}",
        f"Score: <b>{int(grade['score']):+d}</b> / -6..+6",
        f"Peak: <b>{grade['peak_pnl_pct']:.1f}%</b>",
        f"Final: <b>{grade['pnl_pct']:.1f}%</b>",
        f"Min: <b>{grade['min_pnl_pct']:.1f}%</b>",
        f"Observations: <b>{int(grade['observations'])}</b>",
        f"Reason: {reason}",
        "Mode: PAPER_ONLY_CONFIRMATION, no live execution.",
    ])


def format_auto_grade_payload(grade: dict) -> dict:
    """Return a structured Telegram decision payload for the legacy bridge."""
    classification = str(grade["classification"])
    label = str(grade["feedback_label"])
    score = int(grade["score"])
    score_text = f"{score:+d}"
    return {
        "phase": "AUTO_GRADE",
        "tokenAddress": grade["ca"],
        "instrument": grade["ca"],
        "tier": grade.get("tier") or "N/A",
        "probability": None,
        "source": "BOT1_AUTO_GRADER",
        "sourceLabel": "Bot1 Auto Grader",
        "reasons": [f"AUTO_GRADE_{classification}", f"FEEDBACK_{label.upper()}", f"SCORE_{score_text}"],
        "analysis": {
            "classification": classification,
            "feedbackLabel": label,
            "score": score,
            "scoreScale": grade.get("score_scale", "-6..+6"),
            "decision": grade["decision"],
            "peakPnlPct": grade["peak_pnl_pct"],
            "finalPnlPct": grade["pnl_pct"],
            "minPnlPct": grade["min_pnl_pct"],
            "observations": grade["observations"],
        },
        "analysisText": (
            f"Auto grade: {grade['decision']} classified {classification}/{label}. "
            f"Score {score_text} on -6..+6. "
            f"Peak {grade['peak_pnl_pct']:.1f}%, final {grade['pnl_pct']:.1f}%, "
            f"min {grade['min_pnl_pct']:.1f}%, observations {int(grade['observations'])}. "
            f"{grade['reason']} Mode: PAPER_ONLY_CONFIRMATION, no live execution."
        ),
        "paperOrderSuppressed": True,
        "liveExecutionEnabled": False,
    }


def format_auto_grade_edit_text(original_text: str, grade: dict, parse_mode: str | None = None) -> str:
    """Append a compact auto-grade result to the original Telegram decision message."""
    html_mode = str(parse_mode or "").upper() == "HTML"
    marker = "AUTO GRADE RESULT"
    base = str(original_text or "").split(marker, 1)[0].rstrip()
    if not base:
        base = format_auto_grade_message(grade) if html_mode else _plain_auto_grade_message(grade)
    suffix = _html_auto_grade_suffix(grade) if html_mode else _plain_auto_grade_suffix(grade)
    max_len = 3900
    if len(base) + len(suffix) > max_len:
        keep = max(200, max_len - len(suffix) - 20)
        base = f"{base[:keep].rstrip()}\n...[truncated]"
    return f"{base}{suffix}"


def _plain_auto_grade_message(grade: dict) -> str:
    return "\n".join([
        "BOT1 AUTO GRADE",
        f"CA: {grade['ca']}",
        f"Decision: {grade['decision']}",
    ])


def _plain_auto_grade_suffix(grade: dict) -> str:
    score = int(grade["score"])
    return "\n\n".join([
        "",
        "\n".join([
            "AUTO GRADE RESULT",
            f"Classification: {grade['classification']} / {grade['feedback_label']}",
            f"Score: {score:+d} / -6..+6",
            f"Peak: {grade['peak_pnl_pct']:.1f}%",
            f"Final: {grade['pnl_pct']:.1f}%",
            f"Min: {grade['min_pnl_pct']:.1f}%",
            f"Observations: {int(grade['observations'])}",
            f"Reason: {grade['reason']}",
            "Mode: PAPER_ONLY_CONFIRMATION, no live execution.",
        ]),
    ])


def _html_auto_grade_suffix(grade: dict) -> str:
    score = int(grade["score"])
    classification = html.escape(str(grade["classification"]))
    label = html.escape(str(grade["feedback_label"]))
    reason = html.escape(str(grade["reason"]))
    return "\n\n" + "\n".join([
        "<b>AUTO GRADE RESULT</b>",
        f"Classification: <b>{classification}</b> / {label}",
        f"Score: <b>{score:+d}</b> / -6..+6",
        f"Peak: <b>{grade['peak_pnl_pct']:.1f}%</b>",
        f"Final: <b>{grade['pnl_pct']:.1f}%</b>",
        f"Min: <b>{grade['min_pnl_pct']:.1f}%</b>",
        f"Observations: <b>{int(grade['observations'])}</b>",
        f"Reason: {reason}",
        "Mode: PAPER_ONLY_CONFIRMATION, no live execution.",
    ])


def _grade_reason(target: GradeTarget, classification: str, pnl_pct: float, peak_pnl_pct: float) -> str:
    if classification == "TP":
        return f"ENTRY paper trade closed profitably; observed peak {peak_pnl_pct:+.1f}% after entry."
    if classification == "FP":
        return f"ENTRY paper trade closed unprofitably; peak {peak_pnl_pct:.1f}%, realized {pnl_pct:.1f}%."
    if classification == "NOT_EXECUTED":
        return (
            "ENTRY signal did not open a paper position; later peak/final movement is "
            "reference-only and is not a trade result."
        )
    if classification == "FN":
        return f"DECLINE missed runner; peak +{peak_pnl_pct:.1f}% after decline reason {target.reason or 'N/A'}."
    return f"DECLINE was correct; peak {peak_pnl_pct:.1f}%, final {pnl_pct:.1f}%."


def _score_outcome(classification: str, pnl_pct: float, peak_pnl_pct: float, min_pnl_pct: float) -> int:
    if classification == "NOT_EXECUTED":
        return 0
    if classification == "TP":
        return _profit_magnitude_score(peak_pnl_pct)
    if classification == "FN":
        return -_profit_magnitude_score(peak_pnl_pct)
    if classification == "FP":
        return -_loss_magnitude_score(abs(min(pnl_pct, min_pnl_pct)), false_positive=True)
    return _loss_magnitude_score(abs(min(0.0, pnl_pct, min_pnl_pct)), false_positive=False)


def _feedback_label(classification: str) -> str:
    if classification in {"TP", "TN"}:
        return "Benar"
    if classification in {"FP", "FN"}:
        return "Salah"
    return "Netral"


def _profit_magnitude_score(profit_pct: float) -> int:
    value = max(0.0, float(profit_pct or 0.0))
    if value >= 250:
        return 6
    if value >= 150:
        return 5
    if value >= 75:
        return 4
    if value >= 35:
        return 3
    if value >= 15:
        return 2
    return 1


def _loss_magnitude_score(loss_pct: float, false_positive: bool) -> int:
    value = max(0.0, float(loss_pct or 0.0))
    if value >= 40:
        score = 6
    elif value >= 20:
        score = 5
    elif value >= 10:
        score = 4
    elif value >= 5:
        score = 3
    else:
        score = 2
    return max(3, score) if false_positive else score


def _pct_change(entry_price: float, price: float) -> float:
    if entry_price <= 0:
        return 0.0
    return 100.0 * (price - entry_price) / entry_price


def _is_usd_price_source(source: str) -> bool:
    text = str(source or "").upper()
    return text.startswith("DEXSCREENER")


def _parse_dt(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


async def _sleep(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(max(1.0, float(seconds)))
