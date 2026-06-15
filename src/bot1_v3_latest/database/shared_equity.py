from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import uuid


class SharedPaperEquityLedger:
    """Small SQLite ledger shared by Bot1 and Bot3 paper trading."""

    def __init__(self, path: str, starting_equity_usd: float = 1000.0) -> None:
        self.path = Path(path)
        self.starting_equity_usd = float(starting_equity_usd)
        self._init_db()

    def current_equity(self) -> float:
        with sqlite3.connect(self.path) as conn:
            row = conn.execute("SELECT starting_equity_usd, realized_pnl_usd FROM shared_equity_state WHERE id = 1").fetchone()
        if row is None:
            return self.starting_equity_usd
        return float(row[0] or 0.0) + float(row[1] or 0.0)

    def record_realized_pnl(
        self,
        bot_name: str,
        position_id: str,
        symbol: str,
        event_type: str,
        pnl_usd: float,
        pnl_pct: float,
        payload: dict,
    ) -> float:
        pnl = float(pnl_usd or 0.0)
        now = datetime.now(timezone.utc).isoformat()
        event_id = uuid.uuid4().hex
        with sqlite3.connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE shared_equity_state
                SET realized_pnl_usd = realized_pnl_usd + ?, updated_at = ?
                WHERE id = 1
                """,
                (pnl, now),
            )
            row = conn.execute("SELECT starting_equity_usd, realized_pnl_usd FROM shared_equity_state WHERE id = 1").fetchone()
            equity_after = float(row[0] or 0.0) + float(row[1] or 0.0)
            conn.execute(
                """
                INSERT INTO shared_equity_events
                (id, bot_name, position_id, symbol, event_type, pnl_usd, pnl_pct,
                 equity_after_usd, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    bot_name,
                    position_id,
                    symbol,
                    event_type,
                    pnl,
                    float(pnl_pct or 0.0),
                    equity_after,
                    now,
                    json.dumps(payload, default=str, sort_keys=True),
                ),
            )
            conn.commit()
        return equity_after

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS shared_equity_state (
                  id INTEGER PRIMARY KEY CHECK (id = 1),
                  starting_equity_usd REAL NOT NULL,
                  realized_pnl_usd REAL NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shared_equity_events (
                  id TEXT PRIMARY KEY,
                  bot_name TEXT NOT NULL,
                  position_id TEXT,
                  symbol TEXT,
                  event_type TEXT,
                  pnl_usd REAL NOT NULL,
                  pnl_pct REAL NOT NULL,
                  equity_after_usd REAL NOT NULL,
                  created_at TEXT NOT NULL,
                  payload_json TEXT
                );
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO shared_equity_state
                (id, starting_equity_usd, realized_pnl_usd, updated_at)
                VALUES (1, ?, 0.0, ?)
                """,
                (self.starting_equity_usd, datetime.now(timezone.utc).isoformat()),
            )
