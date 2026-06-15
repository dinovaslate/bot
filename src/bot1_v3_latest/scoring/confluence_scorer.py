from __future__ import annotations

from bot1_v3_latest.config import EntryConfig
from bot1_v3_latest.models import CandidateTier, ConfluenceScore, MomentumScore, OrderFlowSnapshot


class ConfluenceScorer:
    """Maps Bayesian probability and hard risk flags to candidate tiers."""

    def __init__(self, config: EntryConfig) -> None:
        self.config = config

    def score(self, momentum: MomentumScore, snapshot: OrderFlowSnapshot) -> ConfluenceScore:
        if snapshot.honeypot_score > self.config.max_honeypot_score and self._has_confirmed_honeypot_evidence(snapshot):
            return ConfluenceScore(CandidateTier.DECLINE, 0.001, "HONEYPOT_SCORE_ABOVE_LIMIT")
        hard_patterns = self._hard_decline_patterns(snapshot)
        if hard_patterns:
            return ConfluenceScore(CandidateTier.DECLINE, momentum.probability, f"ADVERSARIAL_PATTERN:{','.join(hard_patterns)}")
        if momentum.probability >= self.config.tier_s_min_probability:
            return ConfluenceScore(CandidateTier.TIER_S, momentum.probability, "BAYESIAN_TIER_S_ENTRY")
        if momentum.probability >= self.config.tier_a_min_probability:
            return ConfluenceScore(CandidateTier.TIER_A, momentum.probability, "BAYESIAN_TIER_A_MONITOR_CONFIRM")
        if momentum.probability >= self.config.tier_b_min_probability:
            return ConfluenceScore(CandidateTier.TIER_B, momentum.probability, "BAYESIAN_TIER_B_WATCH_ONLY")
        return ConfluenceScore(CandidateTier.DECLINE, momentum.probability, "BAYESIAN_PROBABILITY_TOO_LOW")

    @staticmethod
    def _has_confirmed_honeypot_evidence(snapshot: OrderFlowSnapshot) -> bool:
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        return (
            tick_count >= 5
            or snapshot.sell_tx_count > 0
            or snapshot.max_price_impact_pct > 15.0
            or snapshot.dev_wallet_activity
            or snapshot.insider_wallet_activity
        )

    @staticmethod
    def _hard_decline_patterns(snapshot: OrderFlowSnapshot) -> list[str]:
        patterns = set(snapshot.suspicious_patterns)
        hard: list[str] = []
        if "INSIDER_DUMP" in patterns:
            hard.append("INSIDER_DUMP")
        if "MEV_SANDWICH" in patterns and snapshot.max_price_impact_pct > 15.0:
            hard.append("MEV_SANDWICH")
        if "SYBIL_ATTACK" in patterns and snapshot.buy_tx_count >= 5:
            hard.append("SYBIL_ATTACK")
        if "WHALE_MACHINE" in patterns and snapshot.buy_tx_count + snapshot.sell_tx_count >= 8:
            hard.append("WHALE_MACHINE")
        if (
            "WHALE_PUMP" in patterns
            and snapshot.buy_tx_count >= 5
            and snapshot.unique_buy_wallets <= 3
            and snapshot.whale_concentration_pct > 70.0
        ):
            hard.append("WHALE_PUMP")
        return hard
