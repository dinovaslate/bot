from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid

import aiosqlite

from bot1_v3_latest.models import Position, Transaction


class Ledger:
    """Async SQLite ledger for decisions, positions, and tick data."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    async def record_decision(self, decision_data: dict) -> str:
        decision_id = decision_data.get("id") or uuid.uuid4().hex
        snapshot = decision_data.get("snapshot") or {}
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO decisions
                (id, ca, source, timestamp, tier, probability, momentum_score, decision, reason,
                 dex_liquidity, dex_market_cap, honeypot_score, whale_concentration_pct, wallet_diversity, tx_velocity)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    decision_data.get("ca") or decision_data.get("tokenAddress"),
                    decision_data.get("source", "TELEGRAM"),
                    decision_data.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                    decision_data.get("tier"),
                    decision_data.get("probability"),
                    float(decision_data.get("probability") or 0) * 100,
                    decision_data.get("decision") or decision_data.get("phase"),
                    decision_data.get("reason") or ",".join(decision_data.get("reasons", [])),
                    decision_data.get("dex_liquidity", 0),
                    decision_data.get("dex_market_cap", 0),
                    snapshot.get("honeypot_score", 0),
                    snapshot.get("whale_concentration_pct", 0),
                    snapshot.get("wallet_diversity_score", 0),
                    snapshot.get("tx_velocity_per_sec", 0),
                ),
            )
            await db.commit()
        return decision_id

    async def record_telegram_message(self, decision_id: str, payload: dict, send_result: dict | None) -> None:
        """Store Telegram delivery metadata so later auto-grades can edit the original alert."""
        result = send_result or {}
        message_id = result.get("message_id") or result.get("messageId")
        chat_id = result.get("chat_id") or result.get("chatId")
        if not decision_id or not message_id or not chat_id:
            return
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO telegram_messages
                (decision_id, ca, phase, chat_id, message_id, provider, sent_at,
                 parse_mode, payload_json, message_text)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    payload.get("ca") or payload.get("tokenAddress") or payload.get("instrument"),
                    payload.get("phase") or payload.get("event") or payload.get("decision"),
                    str(chat_id),
                    int(message_id),
                    result.get("provider") or "unknown",
                    datetime.now(timezone.utc).isoformat(),
                    result.get("parse_mode") or result.get("parseMode"),
                    json.dumps(payload, default=str, sort_keys=True),
                    result.get("text") or result.get("message_text") or result.get("textPreview"),
                ),
            )
            await db.commit()

    async def record_position_open(self, position: Position, decision_id: str | None = None) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            if decision_id is None:
                cursor = await db.execute("SELECT decision_id FROM positions WHERE id = ?", (position.id,))
                row = await cursor.fetchone()
                if row and row[0]:
                    decision_id = row[0]
            await db.execute(
                """
                INSERT OR REPLACE INTO positions
                (id, ca, decision_id, entry_time, entry_price, entry_size_usd, tier,
                 peak_price, peak_pnl_pct, partial_tps, remaining_fraction,
                 token_amount, entry_execution_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    position.id,
                    position.ca,
                    decision_id,
                    position.entry_time.isoformat(),
                    position.entry_price,
                    position.entry_size_usd,
                    position.tier,
                    position.peak_price,
                    position.peak_pnl_pct,
                    json.dumps(position.partial_tps_executed),
                    position.remaining_fraction,
                    position.token_amount,
                    json.dumps(position.entry_execution, default=str, sort_keys=True),
                ),
            )
            await db.commit()

    async def record_position_close(self, position_id: str, exit_data: dict) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE positions SET exit_time = ?, exit_price = ?, final_pnl_pct = ?, exit_reason = ?,
                  partial_tps = ?, remaining_fraction = ?, peak_price = ?, peak_pnl_pct = ?,
                  exit_execution_json = ? WHERE id = ?
                """,
                (
                    exit_data.get("exit_time") or datetime.now(timezone.utc).isoformat(),
                    exit_data.get("exit_price"),
                    exit_data.get("pnl_pct"),
                    exit_data.get("exit_reason"),
                    json.dumps(exit_data.get("partial_tps", [])),
                    exit_data.get("remaining_fraction", 0),
                    exit_data.get("peak_price"),
                    exit_data.get("peak_pnl_pct"),
                    json.dumps(exit_data.get("execution") or {}, default=str, sort_keys=True),
                    position_id,
                ),
            )
            await db.commit()

    async def record_transaction(self, tx: Transaction) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO transactions
                (ca, tx_hash, timestamp_us, sender, tx_type, amount_in, amount_out, price, price_impact_pct, is_dev_wallet, is_insider_wallet)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tx.ca, tx.tx_hash, tx.timestamp_us, tx.sender, tx.tx_type.value, tx.amount_in, tx.amount_out, tx.price, tx.price_impact_pct, tx.is_dev_wallet, tx.is_insider_wallet),
            )
            await db.commit()

    async def get_open_positions(self) -> list[Position]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, ca, entry_time, entry_price, entry_size_usd, tier,
                       peak_price, peak_pnl_pct, partial_tps, remaining_fraction,
                       token_amount, entry_execution_json
                FROM positions
                WHERE exit_time IS NULL
                """
            )
            rows = await cursor.fetchall()
        positions: list[Position] = []
        for row in rows:
            positions.append(Position(
                id=row[0], ca=row[1], entry_time=datetime.fromisoformat(row[2]), entry_price=row[3],
                entry_size_usd=row[4], tier=row[5], peak_price=row[6] or 0.0, peak_pnl_pct=row[7] or 0.0,
                partial_tps_executed=json.loads(row[8] or "[]"), remaining_fraction=row[9] if row[9] is not None else 1.0,
                token_amount=float(row[10] or 0.0), entry_execution=json.loads(row[11] or "{}"),
            ))
        return positions

    async def get_recent_closed_position_pnls(self, limit: int = 12) -> list[float]:
        """Return newest-first realized PnL percentages for recently closed paper positions."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT final_pnl_pct
                FROM positions
                WHERE exit_time IS NOT NULL
                  AND final_pnl_pct IS NOT NULL
                ORDER BY exit_time DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            )
            rows = await cursor.fetchall()
        return [float(row[0] or 0.0) for row in rows]

    async def get_daily_summary(self, date: datetime) -> dict:
        day = date.date().isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("SELECT COUNT(*), COALESCE(SUM(final_pnl_pct * entry_size_usd / 100), 0) FROM positions WHERE DATE(exit_time) = DATE(?)", (day,))
            trades, pnl = await cursor.fetchone()
            cursor = await db.execute("SELECT COUNT(*) FROM decisions WHERE DATE(timestamp) = DATE(?)", (day,))
            decisions = (await cursor.fetchone())[0]
        return {"date": day, "closed_trades": trades, "realized_pnl_usd": pnl, "decisions": decisions}
