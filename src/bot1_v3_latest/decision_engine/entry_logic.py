from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from bot1_v3_latest.config import EntryConfig
from bot1_v3_latest.models import CandidateTier, EntryDecision, MomentumScore, OrderFlowSnapshot
from bot1_v3_latest.scoring.confluence_scorer import ConfluenceScorer


@dataclass
class CandidateState:
    ca: str
    first_seen: datetime
    last_probability: float = 0.0
    best_probability: float = 0.0
    tier_a_consecutive_ticks: int = 0
    entered: bool = False
    declined: bool = False
    decline_reason: str | None = None
    declined_at: datetime | None = None
    tier_s_peak_gate_active: bool = False
    tier_s_peak_gate_high_price: float = 0.0
    tier_s_peak_gate_pullback_seen: bool = False
    tier_s_peak_gate_ticks: int = 0
    tier_s_peak_gate_breakout_approved: bool = False
    rescue_attempts: int = 0
    entry_sell_pressure_cooldown_remaining: int = 0


class EntryDecisionEngine:
    """State machine for LISTENING -> WATCH/ENTRY/DECLINE candidate decisions."""

    def __init__(self, config: EntryConfig) -> None:
        self.config = config
        self.confluence = ConfluenceScorer(config)
        self.candidates: dict[str, CandidateState] = {}

    def register_signal(self, ca: str) -> CandidateState:
        state = self.candidates.get(ca)
        if state:
            return state
        if len(self.candidates) >= self.config.max_pending_candidates:
            oldest = min(self.candidates.values(), key=lambda item: item.first_seen)
            self.candidates.pop(oldest.ca, None)
        state = CandidateState(ca=ca, first_seen=datetime.now(timezone.utc))
        self.candidates[ca] = state
        return state

    def evaluate(self, ca: str, snapshot: OrderFlowSnapshot, momentum: MomentumScore) -> EntryDecision:
        state = self.register_signal(ca)
        if state.entered:
            return EntryDecision(ca, CandidateTier.TIER_B, state.last_probability, "WATCH", "ALREADY_ENTERED", 0.0, snapshot, momentum)
        previous_probability = state.last_probability
        state.last_probability = momentum.probability
        state.best_probability = max(state.best_probability, momentum.probability)
        confluence = self.confluence.score(momentum, snapshot)
        if confluence.tier != CandidateTier.TIER_S:
            self._reset_tier_s_peak_gate(state)
        if confluence.tier == CandidateTier.TIER_A:
            state.tier_a_consecutive_ticks += 1
        else:
            state.tier_a_consecutive_ticks = 0
        age_sec = (datetime.now(timezone.utc) - state.first_seen).total_seconds()
        anti_chase_reason = self._anti_chase_reason(snapshot)
        entry_quality_reason = self._entry_quality_block_reason(snapshot)
        entry_block_reason = self._entry_block_reason(state, entry_quality_reason)
        if state.declined:
            if self.config.strict_rescue_entry_enabled:
                strict_block_reason = self._strict_rescue_block_reason(
                    state,
                    snapshot,
                    momentum.probability,
                    previous_probability,
                    confluence.tier,
                )
                if strict_block_reason:
                    return EntryDecision(
                        ca,
                        confluence.tier if confluence.tier != CandidateTier.DECLINE else CandidateTier.TIER_B,
                        confluence.probability,
                        "WATCH",
                        strict_block_reason,
                        0.0,
                        snapshot,
                        momentum,
                    )
                if entry_block_reason:
                    return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", entry_block_reason, 0.0, snapshot, momentum)
                if anti_chase_reason:
                    return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", anti_chase_reason, 0.0, snapshot, momentum)
                peak_gate_reason = self._tier_s_peak_gate_reason(state, snapshot)
                if peak_gate_reason:
                    return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", peak_gate_reason, 0.0, snapshot, momentum)
                state.declined = False
                state.entered = True
                state.rescue_attempts += 1
                self._reset_tier_s_peak_gate(state)
                return EntryDecision(
                    ca,
                    CandidateTier.TIER_S,
                    confluence.probability,
                    "ENTRY",
                    f"STRICT_RESCUE_TIER_S_RECOVERED_FROM:{state.decline_reason or 'DECLINE'}",
                    self._strict_rescue_size_usd(),
                    snapshot,
                    momentum,
                )
            if self._rescue_allowed(state, snapshot, momentum.probability, previous_probability):
                if self.config.tier_a_size_usd <= 0:
                    return EntryDecision(
                        ca,
                        CandidateTier.TIER_A,
                        momentum.probability,
                        "WATCH",
                        "TIER_A_DISABLED_SAFE_MODE",
                        0.0,
                        snapshot,
                        momentum,
                    )
                if entry_block_reason:
                    return EntryDecision(
                        ca,
                        CandidateTier.TIER_A,
                        momentum.probability,
                        "WATCH",
                        entry_block_reason,
                        0.0,
                        snapshot,
                        momentum,
                    )
                if anti_chase_reason:
                    return EntryDecision(
                        ca,
                        CandidateTier.TIER_A,
                        momentum.probability,
                        "WATCH",
                        anti_chase_reason,
                        0.0,
                        snapshot,
                        momentum,
                    )
                state.declined = False
                state.entered = True
                return EntryDecision(
                    ca,
                    CandidateTier.TIER_A,
                    momentum.probability,
                    "ENTRY",
                    f"RESCUE_LANE_RECOVERED_FROM:{state.decline_reason or 'DECLINE'}",
                    self.config.tier_a_size_usd,
                    snapshot,
                    momentum,
                )
            return EntryDecision(
                ca,
                CandidateTier.TIER_B,
                momentum.probability,
                "WATCH",
                "DECLINED_RESCUE_LANE_MONITORING",
                0.0,
                snapshot,
                momentum,
            )
        fast_rescue_reason = self._fast_rescue_entry_reason(snapshot, confluence.probability, previous_probability)
        if fast_rescue_reason:
            if self.config.tier_a_size_usd <= 0:
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", "TIER_A_DISABLED_SAFE_MODE", 0.0, snapshot, momentum)
            if entry_block_reason:
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", entry_block_reason, 0.0, snapshot, momentum)
            if anti_chase_reason:
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", anti_chase_reason, 0.0, snapshot, momentum)
            state.entered = True
            return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "ENTRY", fast_rescue_reason, self.config.tier_a_size_usd, snapshot, momentum)
        if confluence.tier == CandidateTier.TIER_S:
            if entry_block_reason:
                return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", entry_block_reason, 0.0, snapshot, momentum)
            if anti_chase_reason:
                return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", anti_chase_reason, 0.0, snapshot, momentum)
            peak_gate_reason = self._tier_s_peak_gate_reason(state, snapshot)
            if peak_gate_reason:
                return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "WATCH", peak_gate_reason, 0.0, snapshot, momentum)
            entry_reason = "BAYESIAN_TIER_S_BREAKOUT_CONTINUATION" if state.tier_s_peak_gate_breakout_approved else confluence.reason
            self._reset_tier_s_peak_gate(state)
            state.entered = True
            return EntryDecision(ca, CandidateTier.TIER_S, confluence.probability, "ENTRY", entry_reason, self.config.tier_s_size_usd, snapshot, momentum)
        if confluence.tier == CandidateTier.TIER_A:
            if self.config.tier_a_size_usd <= 0:
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", "TIER_A_DISABLED_SAFE_MODE", 0.0, snapshot, momentum)
            if entry_block_reason:
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", entry_block_reason, 0.0, snapshot, momentum)
            if self._tier_a_confirmed(state, age_sec):
                if anti_chase_reason:
                    return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", anti_chase_reason, 0.0, snapshot, momentum)
                state.entered = True
                return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "ENTRY", confluence.reason, self.config.tier_a_size_usd, snapshot, momentum)
            return EntryDecision(ca, CandidateTier.TIER_A, confluence.probability, "WATCH", "TIER_A_WAITING_FOR_STABLE_CONFIRMATION", 0.0, snapshot, momentum)
        if confluence.tier == CandidateTier.TIER_B:
            return EntryDecision(ca, CandidateTier.TIER_B, confluence.probability, "WATCH", confluence.reason, 0.0, snapshot, momentum)
        force_decline = confluence.reason.startswith("HONEYPOT_SCORE_") or confluence.reason.startswith("ADVERSARIAL_PATTERN:")
        if age_sec >= self.config.candidate_timeout_seconds or force_decline:
            state.declined = True
            state.decline_reason = confluence.reason
            state.declined_at = datetime.now(timezone.utc)
            return EntryDecision(ca, CandidateTier.DECLINE, confluence.probability, "DECLINE", confluence.reason, 0.0, snapshot, momentum)
        if momentum.probability > previous_probability + 0.05:
            return EntryDecision(ca, CandidateTier.TIER_B, confluence.probability, "WATCH", "LOW_PROBABILITY_IMPROVING_RESCUE_LANE_ACTIVE", 0.0, snapshot, momentum)
        return EntryDecision(ca, CandidateTier.TIER_B, confluence.probability, "WATCH", "LOW_PROBABILITY_RESCUE_LANE_ACTIVE", 0.0, snapshot, momentum)

    def forget(self, ca: str) -> None:
        self.candidates.pop(ca, None)

    def _rescue_allowed(
        self,
        state: CandidateState,
        snapshot: OrderFlowSnapshot,
        probability: float,
        previous_probability: float,
    ) -> bool:
        if not self.config.rescue_enabled:
            return False
        if not state.declined_at:
            return False
        age_sec = (datetime.now(timezone.utc) - state.declined_at).total_seconds()
        if age_sec > self.config.rescue_window_seconds:
            return False
        return self._rescue_flow_is_healthy(snapshot, probability) and self._probability_jump_ok(probability, previous_probability)

    def _strict_rescue_block_reason(
        self,
        state: CandidateState,
        snapshot: OrderFlowSnapshot,
        probability: float,
        previous_probability: float,
        confluence_tier: CandidateTier,
    ) -> str | None:
        if not self.config.rescue_enabled:
            return "STRICT_RESCUE_DISABLED"
        if not state.declined_at:
            return "STRICT_RESCUE_WAITING_FOR_DECLINE_TIMESTAMP"
        if state.rescue_attempts >= max(1, int(self.config.strict_rescue_max_attempts)):
            return "STRICT_RESCUE_MAX_ATTEMPTS_REACHED"
        age_sec = (datetime.now(timezone.utc) - state.declined_at).total_seconds()
        if age_sec > self.config.rescue_window_seconds:
            return "STRICT_RESCUE_WINDOW_EXPIRED"
        if self.config.strict_rescue_requires_tier_s and confluence_tier != CandidateTier.TIER_S:
            return "STRICT_RESCUE_WAITING_FOR_TIER_S"
        if not self._rescue_flow_is_healthy(snapshot, probability):
            return "STRICT_RESCUE_FLOW_NOT_HEALTHY"
        if not self._probability_jump_ok(probability, previous_probability):
            return "STRICT_RESCUE_PROBABILITY_NOT_IMPROVING"
        if not bool(snapshot.buy_pressure_still_present):
            return "STRICT_RESCUE_BUY_PRESSURE_NOT_PRESENT"
        if snapshot.buy_pressure_score < self.config.strict_rescue_min_buy_pressure_score:
            return "STRICT_RESCUE_BUY_PRESSURE_TOO_WEAK"
        if snapshot.recent_buy_sell_ratio < self.config.strict_rescue_min_recent_buy_sell_ratio:
            return "STRICT_RESCUE_RECENT_BUY_SELL_RATIO_TOO_LOW"
        if snapshot.recent_unique_buyers < self.config.strict_rescue_min_recent_unique_buyers:
            return "STRICT_RESCUE_RECENT_UNIQUE_BUYERS_TOO_LOW"
        if (
            self.config.strict_rescue_max_pullback_from_high_pct > 0
            and snapshot.price_pullback_from_high_pct > self.config.strict_rescue_max_pullback_from_high_pct
        ):
            return "STRICT_RESCUE_PULLBACK_TOO_DEEP"
        return None

    def _strict_rescue_size_usd(self) -> float:
        multiplier = max(0.0, min(1.0, float(self.config.strict_rescue_size_multiplier)))
        if multiplier <= 0:
            return 0.0
        return self.config.tier_s_size_usd * multiplier

    def _fast_rescue_entry_reason(
        self,
        snapshot: OrderFlowSnapshot,
        probability: float,
        previous_probability: float,
    ) -> str | None:
        if not self.config.rescue_enabled:
            return None
        if not self.config.fast_rescue_entry_enabled:
            return None
        if probability >= self.config.tier_a_min_probability:
            return None
        if not self._rescue_flow_is_healthy(snapshot, probability):
            return None
        if not self._probability_jump_ok(probability, previous_probability):
            return None
        return "FAST_TICK_MOMENTUM_RESCUE_ENTRY"

    def _rescue_flow_is_healthy(self, snapshot: OrderFlowSnapshot, probability: float) -> bool:
        if probability < self.config.rescue_min_probability:
            return False
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        if tick_count < self.config.rescue_min_ticks:
            return False
        if snapshot.buy_tx_count < self.config.rescue_min_buy_tx_count:
            return False
        if snapshot.unique_buy_wallets < self.config.rescue_min_unique_buyers:
            return False
        buy_sell_ratio = snapshot.total_buy_volume_sol / max(snapshot.total_sell_volume_sol, 0.001)
        if buy_sell_ratio < self.config.rescue_min_buy_sell_ratio:
            return False
        if snapshot.whale_concentration_pct > self.config.rescue_max_whale_concentration_pct:
            return False
        if snapshot.honeypot_score > self.config.rescue_max_honeypot_score:
            return False
        if snapshot.max_price_impact_pct > self.config.rescue_max_price_impact_pct:
            return False
        hard_patterns = {
            "WHALE_PUMP",
            "INSIDER_DUMP",
            "SYBIL_ATTACK",
            "MEV_SANDWICH",
            "WHALE_MACHINE",
            "COORDINATED_WALLETS",
        }
        if hard_patterns.intersection(snapshot.suspicious_patterns):
            return False
        return True

    def _probability_jump_ok(self, probability: float, previous_probability: float) -> bool:
        if probability >= self.config.tier_a_min_probability:
            return True
        return probability >= previous_probability + self.config.rescue_min_probability_jump

    def _tier_a_confirmed(self, state: CandidateState, age_sec: float) -> bool:
        return (
            age_sec >= self.config.tier_a_confirmation_seconds
            and state.tier_a_consecutive_ticks >= self.config.tier_a_min_consecutive_ticks
        )

    def _entry_quality_block_reason(self, snapshot: OrderFlowSnapshot) -> str | None:
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        if tick_count < self.config.entry_quality_min_ticks:
            return None
        if snapshot.total_buy_volume_sol <= 0 and snapshot.total_sell_volume_sol <= 0:
            return None
        buy_sell_ratio = snapshot.total_buy_volume_sol / max(snapshot.total_sell_volume_sol, 0.001)
        if buy_sell_ratio < self.config.entry_min_buy_sell_ratio:
            if self._recent_buy_pressure_overrides_sell_pressure(snapshot):
                return None
            return "ENTRY_BLOCK_SELL_VOLUME_PRESSURE"
        return None

    def _entry_block_reason(self, state: CandidateState, entry_quality_reason: str | None) -> str | None:
        if entry_quality_reason == "ENTRY_BLOCK_SELL_VOLUME_PRESSURE":
            state.entry_sell_pressure_cooldown_remaining = max(
                state.entry_sell_pressure_cooldown_remaining,
                int(self.config.entry_sell_pressure_cooldown_ticks),
            )
            return entry_quality_reason
        if state.entry_sell_pressure_cooldown_remaining > 0:
            state.entry_sell_pressure_cooldown_remaining -= 1
            return "ENTRY_BLOCK_RECENT_SELL_PRESSURE_COOLDOWN"
        return entry_quality_reason

    def _recent_buy_pressure_overrides_sell_pressure(self, snapshot: OrderFlowSnapshot) -> bool:
        if not self.config.entry_buy_pressure_override_enabled:
            return False
        if not bool(snapshot.buy_pressure_still_present):
            return False
        if snapshot.buy_pressure_score < self.config.entry_buy_pressure_override_min_score:
            return False
        if snapshot.recent_buy_sell_ratio < self.config.entry_buy_pressure_override_min_recent_ratio:
            return False
        if snapshot.recent_unique_buyers < self.config.entry_buy_pressure_override_min_recent_buyers:
            return False
        return True

    def _tier_s_peak_gate_reason(self, state: CandidateState, snapshot: OrderFlowSnapshot) -> str | None:
        state.tier_s_peak_gate_breakout_approved = False
        if not self.config.tier_s_peak_gate_enabled:
            return None
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        if tick_count < self.config.tier_s_peak_gate_min_ticks:
            return None
        if snapshot.current_price <= 0 or snapshot.max_price <= 0 or snapshot.min_price <= 0:
            return None

        buy_sell_ratio = snapshot.total_buy_volume_sol / max(snapshot.total_sell_volume_sol, 0.001)
        near_high = (
            snapshot.price_range_position_pct >= self.config.tier_s_peak_gate_max_range_position_pct
            and snapshot.price_pullback_from_high_pct < self.config.tier_s_peak_gate_min_pullback_pct
        )
        overextended = (
            snapshot.price_extension_from_low_pct >= self.config.tier_s_peak_gate_max_unconfirmed_extension_pct
            or snapshot.rolling_price_change_pct >= self.config.tier_s_peak_gate_max_unconfirmed_extension_pct
        )
        sell_pressure = snapshot.sell_tx_count > 0 and buy_sell_ratio < self.config.tier_s_peak_gate_min_buy_sell_ratio
        should_gate = state.tier_s_peak_gate_active or (near_high and (overextended or sell_pressure))
        if not should_gate:
            return None

        if not state.tier_s_peak_gate_active:
            state.tier_s_peak_gate_active = True
            state.tier_s_peak_gate_high_price = max(snapshot.current_price, snapshot.max_price)
            state.tier_s_peak_gate_pullback_seen = False
            state.tier_s_peak_gate_ticks = 0
        else:
            state.tier_s_peak_gate_high_price = max(
                state.tier_s_peak_gate_high_price,
                snapshot.current_price,
                snapshot.max_price,
            )

        state.tier_s_peak_gate_ticks += 1
        high_price = state.tier_s_peak_gate_high_price
        pullback_from_gate_high_pct = ((high_price - snapshot.current_price) / high_price * 100.0) if high_price > 0 else 0.0
        if (
            snapshot.price_pullback_from_high_pct >= self.config.tier_s_peak_gate_min_pullback_pct
            or pullback_from_gate_high_pct >= self.config.tier_s_peak_gate_min_pullback_pct
        ):
            state.tier_s_peak_gate_pullback_seen = True

        if not state.tier_s_peak_gate_pullback_seen:
            if self._tier_s_breakout_continuation_allowed(
                state,
                snapshot,
                buy_sell_ratio,
                pullback_from_gate_high_pct,
            ):
                state.tier_s_peak_gate_breakout_approved = True
                return None
            return "TIER_S_PEAK_GATE_WAIT_FOR_PULLBACK"

        reclaim_price = high_price * (1.0 - self.config.tier_s_peak_gate_reclaim_from_high_pct / 100.0)
        if snapshot.current_price < reclaim_price:
            return "TIER_S_PEAK_GATE_WAIT_FOR_RECLAIM"
        if buy_sell_ratio < self.config.tier_s_peak_gate_min_buy_sell_ratio:
            return "TIER_S_PEAK_GATE_WAIT_FOR_BUY_DOMINANCE"
        return None

    def _tier_s_breakout_continuation_allowed(
        self,
        state: CandidateState,
        snapshot: OrderFlowSnapshot,
        buy_sell_ratio: float,
        pullback_from_gate_high_pct: float,
    ) -> bool:
        if not self.config.tier_s_peak_gate_breakout_enabled:
            return False
        recent_total = snapshot.recent_buy_tx_count + snapshot.recent_sell_tx_count
        effective_buy_sell_ratio = snapshot.recent_buy_sell_ratio if recent_total > 0 else buy_sell_ratio
        if state.tier_s_peak_gate_ticks < self.config.tier_s_peak_gate_breakout_min_gate_ticks:
            return False
        if pullback_from_gate_high_pct > self.config.tier_s_peak_gate_breakout_max_pullback_pct:
            return False
        if effective_buy_sell_ratio < self.config.tier_s_peak_gate_breakout_min_buy_sell_ratio:
            return False
        if snapshot.unique_buy_wallets < self.config.tier_s_peak_gate_breakout_min_unique_buyers:
            return False
        if snapshot.whale_concentration_pct > self.config.tier_s_peak_gate_breakout_max_whale_concentration_pct:
            return False
        if snapshot.max_price_impact_pct > self.config.tier_s_peak_gate_breakout_max_price_impact_pct:
            return False
        if snapshot.tx_velocity_per_sec > self.config.tier_s_peak_gate_breakout_max_tx_velocity:
            return False
        return True

    @staticmethod
    def _reset_tier_s_peak_gate(state: CandidateState) -> None:
        state.tier_s_peak_gate_active = False
        state.tier_s_peak_gate_high_price = 0.0
        state.tier_s_peak_gate_pullback_seen = False
        state.tier_s_peak_gate_ticks = 0
        state.tier_s_peak_gate_breakout_approved = False

    def _anti_chase_reason(self, snapshot: OrderFlowSnapshot) -> str | None:
        if not self.config.anti_chase_enabled:
            return None
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        if tick_count < self.config.anti_chase_min_ticks:
            return None
        if snapshot.current_price <= 0 or snapshot.max_price <= 0 or snapshot.min_price <= 0:
            return None
        near_high = (
            snapshot.price_range_position_pct >= self.config.anti_chase_max_range_position_pct
            and snapshot.price_pullback_from_high_pct < self.config.anti_chase_min_pullback_from_high_pct
        )
        extended_from_low = snapshot.price_extension_from_low_pct >= self.config.anti_chase_max_extension_from_low_pct
        parabolic_return = snapshot.rolling_price_change_pct >= self.config.anti_chase_max_rolling_return_pct
        dangerous_impact = snapshot.max_price_impact_pct >= self.config.anti_chase_max_price_impact_pct
        if near_high and dangerous_impact:
            return "ANTI_CHASE_WAIT_PRICE_IMPACT_COOLDOWN"
        if near_high and (extended_from_low or parabolic_return):
            return "ANTI_CHASE_WAIT_FOR_PULLBACK"
        return None
