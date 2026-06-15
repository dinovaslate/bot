from __future__ import annotations

from collections import defaultdict

from bot1_v3_latest.models import OrderFlowSnapshot, Transaction, TxType


class HoneypotPatternDetector:
    """Detects fake-pump, sybil, insider-dump, and high-slippage attack patterns."""

    MIN_PATTERN_BUY_TXS = 5
    MIN_MACHINE_TXS = 8

    def detect(self, tx_list: list[Transaction], order_flow: OrderFlowSnapshot) -> list[str]:
        patterns: list[str] = []
        if self._is_whale_pump(tx_list):
            patterns.append("WHALE_PUMP")
        if self._is_insider_dump(tx_list):
            patterns.append("INSIDER_DUMP")
        if self._has_transfer_tax(tx_list):
            patterns.append("TRANSFER_TAX")
        if self._is_sybil_attack(tx_list):
            patterns.append("SYBIL_ATTACK")
        if any(abs(tx.price_impact_pct) > 15.0 for tx in tx_list):
            patterns.append("MEV_SANDWICH")
        if self._is_whale_machine(tx_list, order_flow):
            patterns.append("WHALE_MACHINE")
        if self._coordinated_wallets(tx_list):
            patterns.append("COORDINATED_WALLETS")
        return sorted(set(patterns))

    @staticmethod
    def _buy_wallet_volumes(tx_list: list[Transaction]) -> tuple[dict[str, float], float]:
        wallet_vols: dict[str, float] = defaultdict(float)
        total = 0.0
        for tx in tx_list:
            if tx.tx_type == TxType.BUY:
                wallet_vols[tx.sender] += max(tx.amount_in, 0.0)
                total += max(tx.amount_in, 0.0)
        return dict(wallet_vols), total

    def _is_whale_pump(self, tx_list: list[Transaction]) -> bool:
        wallet_vols, total = self._buy_wallet_volumes(tx_list)
        buy_count = sum(1 for tx in tx_list if tx.tx_type == TxType.BUY)
        if buy_count < self.MIN_PATTERN_BUY_TXS or total <= 0 or not wallet_vols:
            return False
        dominant_share = max(wallet_vols.values()) / total
        return dominant_share > 0.65 and len(wallet_vols) <= 4

    @staticmethod
    def _is_insider_dump(tx_list: list[Transaction]) -> bool:
        dev_sells = sum(tx.amount_in for tx in tx_list if tx.tx_type == TxType.SELL and (tx.is_dev_wallet or tx.is_insider_wallet))
        total_sells = sum(tx.amount_in for tx in tx_list if tx.tx_type == TxType.SELL)
        return total_sells > 0 and dev_sells / total_sells > 0.30

    @staticmethod
    def _has_transfer_tax(tx_list: list[Transaction]) -> bool:
        small_buys = [tx for tx in tx_list if tx.tx_type == TxType.BUY and tx.amount_in < 10.0]
        if not small_buys:
            return False
        avg_impact = sum(abs(tx.price_impact_pct) for tx in small_buys) / len(small_buys)
        return avg_impact > 5.0

    def _is_sybil_attack(self, tx_list: list[Transaction]) -> bool:
        wallet_vols, total = self._buy_wallet_volumes(tx_list)
        unique_buyers = len(wallet_vols)
        buy_count = sum(1 for tx in tx_list if tx.tx_type == TxType.BUY)
        if buy_count < self.MIN_PATTERN_BUY_TXS or total <= 0 or unique_buyers >= 5:
            return False
        hhi = sum((volume / total) ** 2 for volume in wallet_vols.values())
        return hhi > 0.70

    def _is_whale_machine(self, tx_list: list[Transaction], order_flow: OrderFlowSnapshot) -> bool:
        if len(tx_list) < self.MIN_MACHINE_TXS:
            return False
        if order_flow.tx_velocity_per_sec <= 30.0:
            return False
        return order_flow.unique_buy_wallets < 5 or order_flow.wallet_diversity_score < 0.40

    @staticmethod
    def _coordinated_wallets(tx_list: list[Transaction]) -> bool:
        buys = [tx for tx in tx_list if tx.tx_type == TxType.BUY]
        unique_buyers = {tx.sender for tx in buys}
        if len(buys) < HoneypotPatternDetector.MIN_PATTERN_BUY_TXS or len(unique_buyers) >= 10:
            return False
        timestamps = [tx.timestamp_us for tx in buys]
        return max(timestamps) - min(timestamps) < 3_000_000
