from __future__ import annotations

import argparse
import asyncio
import json

from bot1_v3_latest.backtesting.historical_replay import HistoricalBacktester
from bot1_v3_latest.config import load_config


def print_summary(summary: dict) -> None:
    """Print a compact human-readable backtest report."""
    print("BOT1 v3.1 Historical Replay Backtest")
    print("=" * 60)
    for key in [
        "total_signals_tested",
        "total_simulated_entries",
        "total_simulated_declines",
        "TP",
        "FP",
        "FN",
        "TN",
        "win_rate_pct",
        "false_positive_rate_pct",
        "false_negative_rate_pct",
        "average_pnl_pct",
        "median_pnl_pct",
        "max_drawdown_per_trade_pct",
        "average_peak_capture_pct",
    ]:
        value = summary.get(key)
        if isinstance(value, float):
            print(f"{key}: {value:.2f}")
        else:
            print(f"{key}: {value}")
    print("\nTier performance")
    print(json.dumps(summary.get("tier_performance", {}), indent=2))
    print("\nMost common decline reasons")
    for reason, count in summary.get("most_common_decline_reasons", []):
        print(f"- {reason}: {count}")
    print("\nMost common fake-pump reasons")
    for reason, count in summary.get("most_common_fake_pump_reasons", []):
        print(f"- {reason}: {count}")
    print("\nBayesian calibration")
    for row in summary.get("bayesian_calibration", []):
        print(f"Predicted {row['probability_bucket']}: samples={row['samples']} actual_runner_rate={row['actual_runner_rate_pct']:.1f}%")


async def amain() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/development.yaml")
    parser.add_argument("--min-transactions", type=int, default=20)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    backtester = HistoricalBacktester(config.storage.sqlite_path, entry_config=config.entry, window_seconds=config.order_flow.monitoring_window_seconds)
    summary = await backtester.run(min_transactions=args.min_transactions, limit=args.limit)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_summary(summary)


if __name__ == "__main__":
    asyncio.run(amain())
