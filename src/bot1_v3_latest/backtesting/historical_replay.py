from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import mean, median
from typing import Any

import aiosqlite

from bot1_v3_latest.config import EntryConfig
from bot1_v3_latest.decision_engine.entry_logic import EntryDecisionEngine
from bot1_v3_latest.event_processing.order_flow_analyzer import OrderFlowAnalyzer
from bot1_v3_latest.models import CandidateTier, EntryDecision, Transaction, TxType
from bot1_v3_latest.scoring.bayesian_momentum_scorer import BayesianMomentumScorer


@dataclass
class TokenReplayResult:
    """Backtest result for one CA replay."""

    ca: str
    tx_count: int
    simulated_entry: EntryDecision | None
    entry_price: float | None
    final_price: float | None
    peak_price: float | None
    max_drawdown_pct: float
    actual_runner: bool
    final_pnl_pct: float | None
    peak_pnl_pct: float | None
    peak_capture_pct: float | None
    fake_pump_reasons: list[str] = field(default_factory=list)
    decline_reason: str | None = None
    max_probability: float = 0.0
    max_probability_tier: str = "DECLINE"

    @property
    def confusion_label(self) -> str:
        entered = self.simulated_entry is not None and self.simulated_entry.action == "ENTRY"
        if entered and self.actual_runner:
            return "TP"
        if entered and not self.actual_runner:
            return "FP"
        if not entered and self.actual_runner:
            return "FN"
        return "TN"


class HistoricalBacktester:
    """Replays stored ticks through the same core pipeline used by live trading."""

    def __init__(
        self,
        db_path: str,
        entry_config: EntryConfig | None = None,
        window_seconds: int = 30,
        runner_peak_threshold_pct: float = 30.0,
    ) -> None:
        self.db_path = db_path
        self.entry_config = entry_config or EntryConfig()
        self.window_seconds = window_seconds
        self.runner_peak_threshold_pct = runner_peak_threshold_pct

    async def run(self, min_transactions: int = 20, limit: int | None = None) -> dict[str, Any]:
        """Replay all CAs with sufficient tick history and return aggregate metrics."""
        token_ids = await self._load_token_ids(min_transactions, limit)
        results = [await self.replay_token(ca) for ca in token_ids]
        return self.summarize(results)

    async def replay_token(self, ca: str) -> TokenReplayResult:
        """Replay one CA chronologically through order-flow, scoring, and entry logic."""
        txs = await self._load_transactions(ca)
        analyzer = OrderFlowAnalyzer(window_seconds=self.window_seconds)
        scorer = BayesianMomentumScorer()
        engine = EntryDecisionEngine(self.entry_config)
        engine.register_signal(ca)
        simulated_entry: EntryDecision | None = None
        entry_price: float | None = None
        peak_price: float | None = None
        trough_price: float | None = None
        max_drawdown_pct = 0.0
        fake_reasons: list[str] = []
        decline_reason: str | None = None
        max_probability = 0.0
        max_probability_tier = CandidateTier.DECLINE.value

        for tx in txs:
            snapshot = analyzer.add_transaction(tx)
            momentum = scorer.score(snapshot)
            decision = engine.evaluate(ca, snapshot, momentum)
            if decision.probability > max_probability:
                max_probability = decision.probability
                max_probability_tier = decision.tier.value
            if snapshot.suspicious_patterns:
                fake_reasons.extend(snapshot.suspicious_patterns)
            if decision.action == "DECLINE":
                decline_reason = decision.reason
            if decision.action == "ENTRY" and simulated_entry is None:
                simulated_entry = decision
                entry_price = tx.price
                peak_price = tx.price
                trough_price = tx.price
            if simulated_entry and entry_price:
                peak_price = max(peak_price or tx.price, tx.price)
                trough_price = min(trough_price or tx.price, tx.price)
                drawdown = (tx.price - (peak_price or tx.price)) / (peak_price or tx.price) * 100 if peak_price else 0.0
                max_drawdown_pct = min(max_drawdown_pct, drawdown)

        first_price = txs[0].price if txs else None
        final_price = txs[-1].price if txs else None
        observed_peak = max((tx.price for tx in txs), default=None)
        actual_runner = bool(first_price and observed_peak and ((observed_peak - first_price) / first_price * 100.0) >= self.runner_peak_threshold_pct)
        final_pnl_pct = ((final_price - entry_price) / entry_price * 100.0) if entry_price and final_price else None
        peak_pnl_pct = ((observed_peak - entry_price) / entry_price * 100.0) if entry_price and observed_peak else None
        peak_capture_pct = (final_pnl_pct / peak_pnl_pct * 100.0) if final_pnl_pct is not None and peak_pnl_pct and peak_pnl_pct > 0 else None
        return TokenReplayResult(
            ca=ca,
            tx_count=len(txs),
            simulated_entry=simulated_entry,
            entry_price=entry_price,
            final_price=final_price,
            peak_price=observed_peak,
            max_drawdown_pct=max_drawdown_pct,
            actual_runner=actual_runner,
            final_pnl_pct=final_pnl_pct,
            peak_pnl_pct=peak_pnl_pct,
            peak_capture_pct=peak_capture_pct,
            fake_pump_reasons=sorted(set(fake_reasons)),
            decline_reason=decline_reason,
            max_probability=max_probability,
            max_probability_tier=max_probability_tier,
        )

    def summarize(self, results: list[TokenReplayResult]) -> dict[str, Any]:
        """Create aggregate backtest and calibration output."""
        labels = Counter(item.confusion_label for item in results)
        entries = [item for item in results if item.simulated_entry]
        declines = [item for item in results if not item.simulated_entry]
        pnls = [item.final_pnl_pct for item in entries if item.final_pnl_pct is not None]
        peak_captures = [item.peak_capture_pct for item in entries if item.peak_capture_pct is not None]
        fake_reasons = Counter(reason for item in results for reason in item.fake_pump_reasons)
        decline_reasons = Counter(item.decline_reason for item in declines if item.decline_reason)
        tier_stats = self._tier_stats(entries)
        calibration = self._calibration(results)
        fp = labels["FP"]
        tp = labels["TP"]
        fn = labels["FN"]
        tn = labels["TN"]
        return {
            "total_signals_tested": len(results),
            "total_simulated_entries": len(entries),
            "total_simulated_declines": len(declines),
            "TP": tp,
            "FP": fp,
            "FN": fn,
            "TN": tn,
            "win_rate_pct": tp / max(tp + fp, 1) * 100.0,
            "false_positive_rate_pct": fp / max(fp + tn, 1) * 100.0,
            "false_negative_rate_pct": fn / max(fn + tp, 1) * 100.0,
            "average_pnl_pct": mean(pnls) if pnls else 0.0,
            "median_pnl_pct": median(pnls) if pnls else 0.0,
            "max_drawdown_per_trade_pct": min((item.max_drawdown_pct for item in entries), default=0.0),
            "average_peak_capture_pct": mean(peak_captures) if peak_captures else 0.0,
            "tier_performance": tier_stats,
            "most_common_decline_reasons": decline_reasons.most_common(10),
            "most_common_fake_pump_reasons": fake_reasons.most_common(10),
            "bayesian_calibration": calibration,
            "missed_runners": [item.ca for item in results if item.confusion_label == "FN"][:50],
            "fake_pumps_rejected": [item.ca for item in results if not item.simulated_entry and item.fake_pump_reasons][:50],
        }

    @staticmethod
    def _tier_stats(entries: list[TokenReplayResult]) -> dict[str, dict[str, Any]]:
        by_tier: dict[str, list[TokenReplayResult]] = defaultdict(list)
        for item in entries:
            by_tier[item.simulated_entry.tier.value if item.simulated_entry else "NONE"].append(item)
        output: dict[str, dict[str, Any]] = {}
        for tier, rows in by_tier.items():
            pnls = [row.final_pnl_pct for row in rows if row.final_pnl_pct is not None]
            wins = sum(1 for row in rows if row.confusion_label == "TP")
            output[tier] = {
                "entries": len(rows),
                "wins": wins,
                "win_rate_pct": wins / len(rows) * 100.0 if rows else 0.0,
                "avg_pnl_pct": mean(pnls) if pnls else 0.0,
            }
        return output

    @staticmethod
    def _calibration(results: list[TokenReplayResult]) -> list[dict[str, Any]]:
        buckets = [(0.90, 1.01), (0.80, 0.90), (0.70, 0.80), (0.60, 0.70), (0.50, 0.60), (0.00, 0.50)]
        output: list[dict[str, Any]] = []
        for low, high in buckets:
            rows = [item for item in results if low <= item.max_probability < high]
            actual = sum(1 for item in rows if item.actual_runner)
            output.append({
                "probability_bucket": f"{low:.2f}-{high:.2f}",
                "samples": len(rows),
                "actual_runner_rate_pct": actual / len(rows) * 100.0 if rows else 0.0,
            })
        return output

    async def _load_token_ids(self, min_transactions: int, limit: int | None) -> list[str]:
        query = "SELECT ca FROM transactions GROUP BY ca HAVING COUNT(*) >= ? ORDER BY COUNT(*) DESC"
        if limit:
            query += f" LIMIT {int(limit)}"
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(query, (min_transactions,))
            rows = await cursor.fetchall()
        return [row[0] for row in rows]

    async def _load_transactions(self, ca: str) -> list[Transaction]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT ca, tx_hash, timestamp_us, sender, tx_type, amount_in, amount_out, price,
                       price_impact_pct, is_dev_wallet, is_insider_wallet
                FROM transactions WHERE ca = ? ORDER BY timestamp_us ASC
                """,
                (ca,),
            )
            rows = await cursor.fetchall()
        return [
            Transaction(
                ca=row[0],
                tx_hash=row[1] or "",
                timestamp_us=int(row[2]),
                sender=row[3] or "unknown",
                tx_type=TxType(row[4]),
                amount_in=float(row[5] or 0),
                amount_out=float(row[6] or 0),
                price=float(row[7] or 0),
                price_impact_pct=float(row[8] or 0),
                is_dev_wallet=bool(row[9]),
                is_insider_wallet=bool(row[10]),
            )
            for row in rows
        ]
