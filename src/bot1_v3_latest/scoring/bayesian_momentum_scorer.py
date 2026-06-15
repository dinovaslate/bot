from __future__ import annotations

from bot1_v3_latest.models import MomentumScore, OrderFlowSnapshot


class BayesianMomentumScorer:
    """Naive-Bayes scorer for P(runner | tick-level order-flow evidence)."""

    def __init__(self, prior_runner: float = 0.15) -> None:
        self.prior_runner = prior_runner
        self.prior_not_runner = 1.0 - prior_runner
        self.runner = {
            "wallet_diversity": {"<10": 0.05, "10-30": 0.25, "30-50": 0.50, "50-100": 0.75, ">100": 0.90},
            "whale_concentration": {">70%": 0.05, "50-70%": 0.15, "30-50%": 0.40, "20-30%": 0.70, "<20%": 0.90},
            "buy_sell_ratio": {"<1.0": 0.05, "1.0-1.5": 0.25, "1.5-2.0": 0.50, "2.0-3.0": 0.60, ">3.0": 0.55},
            "insider_activity": {"yes": 0.02, "no": 0.85},
            "tx_velocity": {"<0.5": 0.05, "0.5-2": 0.30, "2-10": 0.75, "10-30": 0.80, ">30": 0.15},
            "buy_pressure": {"unknown": 0.50, "weak": 0.10, "neutral": 0.35, "strong": 0.80, "dominant": 0.90},
            "honeypot_score": {"<0.2": 0.90, "0.2-0.4": 0.60, "0.4-0.6": 0.30, "0.6-0.8": 0.10, ">0.8": 0.01},
        }
        self.not_runner = {
            "wallet_diversity": {"<10": 0.50, "10-30": 0.40, "30-50": 0.30, "50-100": 0.20, ">100": 0.10},
            "whale_concentration": {">70%": 0.50, "50-70%": 0.35, "30-50%": 0.30, "20-30%": 0.20, "<20%": 0.10},
            "buy_sell_ratio": {"<1.0": 0.40, "1.0-1.5": 0.30, "1.5-2.0": 0.30, "2.0-3.0": 0.25, ">3.0": 0.20},
            "insider_activity": {"yes": 0.20, "no": 0.50},
            "tx_velocity": {"<0.5": 0.30, "0.5-2": 0.30, "2-10": 0.25, "10-30": 0.20, ">30": 0.30},
            "buy_pressure": {"unknown": 0.50, "weak": 0.55, "neutral": 0.35, "strong": 0.18, "dominant": 0.10},
            "honeypot_score": {"<0.2": 0.30, "0.2-0.4": 0.30, "0.4-0.6": 0.35, "0.6-0.8": 0.40, ">0.8": 0.50},
        }

    def score(self, snapshot: OrderFlowSnapshot) -> MomentumScore:
        """Return the posterior probability and explain which signals helped or hurt."""
        hard_reason = self._hard_reject(snapshot)
        if hard_reason:
            return MomentumScore(0.001, "HIGH", "DECLINE", [], [hard_reason], 1.0)
        buckets = self._buckets(snapshot)
        joint_runner = 1.0
        joint_not_runner = 1.0
        signals_for: list[str] = []
        signals_against: list[str] = []
        strengths: list[float] = []
        for signal, bucket in buckets.items():
            p_runner = self.runner[signal][bucket]
            p_not = self.not_runner[signal][bucket]
            joint_runner *= p_runner
            joint_not_runner *= p_not
            strengths.append(abs(p_runner - p_not))
            label = f"{signal}={bucket}"
            if p_runner > p_not:
                signals_for.append(label)
            else:
                signals_against.append(label)
        numerator = joint_runner * self.prior_runner
        denominator = numerator + joint_not_runner * self.prior_not_runner
        posterior = numerator / denominator if denominator > 0 else self.prior_runner
        posterior = max(0.001, min(0.999, posterior))
        confidence = "HIGH" if posterior > 0.80 else "MEDIUM" if posterior > 0.60 else "LOW" if posterior > 0.40 else "VERY_LOW"
        recommendation = "ENTRY" if posterior > 0.85 else "WAIT" if posterior > 0.70 else "DECLINE"
        evidence_strength = sum(strengths) / len(strengths) if strengths else 0.0
        return MomentumScore(round(posterior, 6), confidence, recommendation, signals_for, signals_against, round(evidence_strength, 6))

    @staticmethod
    def _hard_reject(snapshot: OrderFlowSnapshot) -> str | None:
        if snapshot.honeypot_score > 0.85 and BayesianMomentumScorer._has_confirmed_honeypot_evidence(snapshot):
            return "HARD_REJECT_HONEYPOT_SCORE"
        if snapshot.insider_wallet_activity or snapshot.dev_wallet_activity:
            return "HARD_REJECT_INSIDER_ACTIVITY"
        if "INSIDER_DUMP" in snapshot.suspicious_patterns:
            return "HARD_REJECT_INSIDER_DUMP"
        if "MEV_SANDWICH" in snapshot.suspicious_patterns and snapshot.max_price_impact_pct > 20.0:
            return "HARD_REJECT_MEV_SANDWICH"
        return None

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
    def _buckets(snapshot: OrderFlowSnapshot) -> dict[str, str]:
        buyers = snapshot.unique_buy_wallets
        if buyers < 10:
            diversity_bucket = "<10"
        elif buyers < 30:
            diversity_bucket = "10-30"
        elif buyers < 50:
            diversity_bucket = "30-50"
        elif buyers <= 100:
            diversity_bucket = "50-100"
        else:
            diversity_bucket = ">100"
        whale = snapshot.whale_concentration_pct
        if whale > 70:
            whale_bucket = ">70%"
        elif whale > 50:
            whale_bucket = "50-70%"
        elif whale > 30:
            whale_bucket = "30-50%"
        elif whale > 20:
            whale_bucket = "20-30%"
        else:
            whale_bucket = "<20%"
        ratio = snapshot.total_buy_volume_sol / max(snapshot.total_sell_volume_sol, 0.001)
        if ratio < 1.0:
            ratio_bucket = "<1.0"
        elif ratio < 1.5:
            ratio_bucket = "1.0-1.5"
        elif ratio < 2.0:
            ratio_bucket = "1.5-2.0"
        elif ratio < 3.0:
            ratio_bucket = "2.0-3.0"
        else:
            ratio_bucket = ">3.0"
        velocity = snapshot.tx_velocity_per_sec
        if velocity < 0.5:
            velocity_bucket = "<0.5"
        elif velocity < 2:
            velocity_bucket = "0.5-2"
        elif velocity < 10:
            velocity_bucket = "2-10"
        elif velocity <= 30:
            velocity_bucket = "10-30"
        else:
            velocity_bucket = ">30"
        honeypot = snapshot.honeypot_score
        if honeypot < 0.2:
            hpot_bucket = "<0.2"
        elif honeypot < 0.4:
            hpot_bucket = "0.2-0.4"
        elif honeypot < 0.6:
            hpot_bucket = "0.4-0.6"
        elif honeypot <= 0.8:
            hpot_bucket = "0.6-0.8"
        else:
            hpot_bucket = ">0.8"
        recent_total = snapshot.recent_buy_tx_count + snapshot.recent_sell_tx_count
        if recent_total <= 0:
            pressure_bucket = "unknown"
        elif snapshot.buy_pressure_score >= 0.78 and snapshot.recent_buy_sell_ratio >= 2.0:
            pressure_bucket = "dominant"
        elif snapshot.buy_pressure_score >= 0.62 and snapshot.recent_buy_sell_ratio >= 1.15:
            pressure_bucket = "strong"
        elif snapshot.buy_pressure_score >= 0.45:
            pressure_bucket = "neutral"
        else:
            pressure_bucket = "weak"
        return {
            "wallet_diversity": diversity_bucket,
            "whale_concentration": whale_bucket,
            "buy_sell_ratio": ratio_bucket,
            "insider_activity": "yes" if snapshot.dev_wallet_activity or snapshot.insider_wallet_activity else "no",
            "tx_velocity": velocity_bucket,
            "buy_pressure": pressure_bucket,
            "honeypot_score": hpot_bucket,
        }
