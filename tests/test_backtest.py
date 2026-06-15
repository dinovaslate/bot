from pathlib import Path

import aiosqlite
import pytest

from bot1_v3_latest.backtesting.historical_replay import HistoricalBacktester
from bot1_v3_latest.database.schema import init_db
from bot1_v3_latest.models import Transaction, TxType
from bot1_v3_latest.database.ledger import Ledger


@pytest.mark.asyncio
async def test_backtest_replay_reports_core_metrics(tmp_path: Path):
    db_path = str(tmp_path / "bt.sqlite")
    init_db(db_path)
    ledger = Ledger(db_path)
    ca = "CA111111111111111111111111111111111111111"
    for i in range(40):
        await ledger.record_transaction(Transaction(
            ca=ca,
            tx_hash=f"tx{i}",
            timestamp_us=i * 1_000_000,
            sender=f"w{i}",
            tx_type=TxType.BUY if i % 3 else TxType.SELL,
            amount_in=1.0,
            amount_out=1.0,
            price=1.0 + i * 0.02,
            price_impact_pct=0.1,
        ))
    summary = await HistoricalBacktester(db_path).run(min_transactions=20)
    assert summary["total_signals_tested"] == 1
    assert {"TP", "FP", "FN", "TN"}.issubset(summary.keys())
    assert "bayesian_calibration" in summary
