from __future__ import annotations

from datetime import datetime

import aiosqlite


class MetricsCalculator:
    """Calculates daily paper-trading KPIs from the ledger."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    async def calculate_daily_metrics(self, date: datetime) -> dict:
        day = date.date().isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT tier, entry_size_usd, final_pnl_pct, peak_pnl_pct FROM positions WHERE DATE(exit_time) = DATE(?)",
                (day,),
            )
            positions = await cursor.fetchall()
            cursor = await db.execute("SELECT COUNT(*) FROM decisions WHERE DATE(timestamp) = DATE(?) AND decision = 'DECLINE'", (day,))
            declines = (await cursor.fetchone())[0]
        total = len(positions)
        wins = sum(1 for row in positions if (row[2] or 0) > 0)
        realized = sum((row[1] or 0) * (row[2] or 0) / 100 for row in positions)
        peak_captures = [((row[2] or 0) / row[3] * 100) for row in positions if row[3] and row[3] > 0]
        return {
            "date": day,
            "total_trades": total,
            "wins": wins,
            "losses": max(total - wins, 0),
            "win_rate_pct": wins / total * 100 if total else 0.0,
            "realized_pnl_usd": realized,
            "avg_peak_capture_pct": sum(peak_captures) / len(peak_captures) if peak_captures else 0.0,
            "declines": declines,
        }

    async def calculate_fn_rate(self, lookback_days: int = 7) -> float:
        return 0.0
