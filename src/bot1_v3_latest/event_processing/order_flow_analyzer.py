from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable

from bot1_v3_latest.models import OrderFlowSnapshot, Transaction, TxType
from bot1_v3_latest.event_processing.honeypot_detector import HoneypotPatternDetector


class OrderFlowAnalyzer:
    """Maintains a sliding tick buffer and recalculates flow metrics after every transaction."""

    def __init__(self, window_seconds: int = 30, detector: HoneypotPatternDetector | None = None) -> None:
        self.window_us = int(window_seconds * 1_000_000)
        self.buffers: dict[str, list[Transaction]] = defaultdict(list)
        self.snapshots: dict[str, OrderFlowSnapshot] = {}
        self.detector = detector or HoneypotPatternDetector()

    def add_transaction(self, tx: Transaction) -> OrderFlowSnapshot:
        """Append a transaction, prune old ticks, and return a fresh snapshot."""
        buffer = self.buffers[tx.ca]
        buffer.append(tx)
        cutoff = tx.timestamp_us - self.window_us
        self.buffers[tx.ca] = [item for item in buffer if item.timestamp_us >= cutoff]
        snapshot = self._build_snapshot(tx.ca, self.buffers[tx.ca])
        self.snapshots[tx.ca] = snapshot
        return snapshot

    def get_snapshot(self, ca: str) -> OrderFlowSnapshot:
        """Return the latest snapshot for a CA or an empty snapshot."""
        return self.snapshots.get(ca) or self._build_snapshot(ca, self.buffers.get(ca, []))

    def clear_buffer(self, ca: str) -> None:
        """Remove all buffered data for a CA."""
        self.buffers.pop(ca, None)
        self.snapshots.pop(ca, None)

    def _build_snapshot(self, ca: str, txs: Iterable[Transaction]) -> OrderFlowSnapshot:
        tx_list = list(txs)
        buy_txs = [tx for tx in tx_list if tx.tx_type == TxType.BUY]
        sell_txs = [tx for tx in tx_list if tx.tx_type == TxType.SELL]
        wallet_vols: dict[str, float] = defaultdict(float)
        for tx in buy_txs:
            wallet_vols[tx.sender] += max(tx.amount_in, 0.0)
        total_buy = sum(wallet_vols.values())
        total_sell = sum(max(tx.amount_in, 0.0) for tx in sell_txs)
        shares = [volume / total_buy for volume in wallet_vols.values()] if total_buy > 0 else []
        hhi = sum(share**2 for share in shares)
        diversity = 1.0 - min(hhi, 1.0) if shares else 0.0
        whale_pct = (max(wallet_vols.values()) / total_buy * 100.0) if wallet_vols and total_buy > 0 else 0.0
        impacts = [abs(tx.price_impact_pct) for tx in tx_list]
        prices = [tx.price for tx in tx_list if tx.price > 0]
        recent_txs = self._recent_txs(tx_list)
        recent_buy_txs = [tx for tx in recent_txs if tx.tx_type == TxType.BUY]
        recent_sell_txs = [tx for tx in recent_txs if tx.tx_type == TxType.SELL]
        recent_buy_volume = sum(max(tx.amount_in, 0.0) for tx in recent_buy_txs)
        recent_sell_volume = sum(max(tx.amount_in, 0.0) for tx in recent_sell_txs)
        recent_buyers = len({tx.sender for tx in recent_buy_txs})
        recent_sellers = len({tx.sender for tx in recent_sell_txs})
        recent_buy_sell_ratio = recent_buy_volume / max(recent_sell_volume, 0.001) if recent_txs else 0.0
        buy_pressure_score = self._buy_pressure_score(
            recent_buy_volume,
            recent_sell_volume,
            len(recent_buy_txs),
            len(recent_sell_txs),
            recent_buyers,
            recent_sellers,
        )
        first_price = prices[0] if prices else 0.0
        current_price = prices[-1] if prices else 0.0
        min_price = min(prices) if prices else 0.0
        max_price = max(prices) if prices else 0.0
        rolling_change_pct = ((current_price - first_price) / first_price * 100.0) if first_price > 0 else 0.0
        extension_from_low_pct = ((current_price - min_price) / min_price * 100.0) if min_price > 0 else 0.0
        pullback_from_high_pct = ((max_price - current_price) / max_price * 100.0) if max_price > 0 else 0.0
        range_position_pct = (
            (current_price - min_price) / (max_price - min_price) * 100.0
            if max_price > min_price
            else 0.0
        )
        velocity = self._velocity(tx_list)
        dev_activity = any(tx.is_dev_wallet for tx in tx_list)
        insider_activity = any(tx.is_insider_wallet for tx in tx_list)
        smart_money_sells = sum(1 for tx in sell_txs if tx.is_insider_wallet)
        provisional = OrderFlowSnapshot(
            timestamp=datetime.now(timezone.utc),
            ca=ca,
            total_buy_volume_sol=total_buy,
            total_sell_volume_sol=total_sell,
            buy_tx_count=len(buy_txs),
            sell_tx_count=len(sell_txs),
            unique_buy_wallets=len({tx.sender for tx in buy_txs}),
            unique_sell_wallets=len({tx.sender for tx in sell_txs}),
            wallet_diversity_score=round(diversity, 6),
            whale_concentration_pct=round(whale_pct, 6),
            smart_money_sells=smart_money_sells,
            dev_wallet_activity=dev_activity,
            insider_wallet_activity=insider_activity,
            avg_price_impact_pct=(sum(impacts) / len(impacts)) if impacts else 0.0,
            max_price_impact_pct=max(impacts) if impacts else 0.0,
            tx_velocity_per_sec=velocity,
            current_price=current_price,
            first_price=first_price,
            min_price=min_price,
            max_price=max_price,
            rolling_price_change_pct=round(rolling_change_pct, 6),
            price_extension_from_low_pct=round(extension_from_low_pct, 6),
            price_pullback_from_high_pct=round(pullback_from_high_pct, 6),
            price_range_position_pct=round(range_position_pct, 6),
            recent_buy_volume_sol=round(recent_buy_volume, 9),
            recent_sell_volume_sol=round(recent_sell_volume, 9),
            recent_buy_tx_count=len(recent_buy_txs),
            recent_sell_tx_count=len(recent_sell_txs),
            recent_unique_buyers=recent_buyers,
            recent_unique_sellers=recent_sellers,
            recent_buy_sell_ratio=round(recent_buy_sell_ratio, 6),
            buy_pressure_score=buy_pressure_score,
            buy_pressure_still_present=(
                buy_pressure_score >= 0.62
                and recent_buyers >= 3
                and recent_buy_volume >= recent_sell_volume * 1.15
            ),
            honeypot_score=0.0,
            suspicious_patterns=[],
        )
        patterns = self.detector.detect(tx_list, provisional)
        honeypot_score = self._honeypot_score(provisional)
        return OrderFlowSnapshot(**{**provisional.__dict__, "honeypot_score": honeypot_score, "suspicious_patterns": patterns})

    @staticmethod
    def _velocity(txs: list[Transaction]) -> float:
        if len(txs) < 2:
            return 0.0
        timestamps = [tx.timestamp_us for tx in txs]
        duration = (max(timestamps) - min(timestamps)) / 1_000_000
        return len(txs) / max(duration, 0.001)

    @staticmethod
    def _recent_txs(txs: list[Transaction]) -> list[Transaction]:
        if not txs:
            return []
        latest_ts = max(tx.timestamp_us for tx in txs)
        return [tx for tx in txs if latest_ts - tx.timestamp_us <= 8_000_000]

    @staticmethod
    def _buy_pressure_score(
        buy_volume: float,
        sell_volume: float,
        buy_count: int,
        sell_count: int,
        unique_buyers: int,
        unique_sellers: int,
    ) -> float:
        total_volume = buy_volume + sell_volume
        total_count = buy_count + sell_count
        total_unique = unique_buyers + unique_sellers
        if total_volume <= 0 and total_count <= 0:
            return 0.0
        volume_component = buy_volume / total_volume if total_volume > 0 else 0.0
        count_component = buy_count / total_count if total_count > 0 else 0.0
        diversity_component = unique_buyers / total_unique if total_unique > 0 else 0.0
        score = (volume_component * 0.50) + (count_component * 0.30) + (diversity_component * 0.20)
        return round(max(0.0, min(score, 1.0)), 6)

    @staticmethod
    def _honeypot_score(snapshot: OrderFlowSnapshot) -> float:
        score = 0.0
        score += min(snapshot.whale_concentration_pct / 50.0, 1.0) * 0.30
        score += (1.0 - snapshot.wallet_diversity_score) * 0.20
        score += (1.0 - snapshot.wallet_diversity_score) * 0.15 if snapshot.unique_buy_wallets < 5 else 0.0
        score += 0.20 if snapshot.dev_wallet_activity and snapshot.smart_money_sells > 0 else 0.0
        score += min(snapshot.max_price_impact_pct / 10.0, 1.0) * 0.20
        score += 0.10 if snapshot.tx_velocity_per_sec > 30.0 else 0.0
        return min(round(score, 6), 1.0)
