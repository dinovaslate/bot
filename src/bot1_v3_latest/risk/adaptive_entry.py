from __future__ import annotations

from dataclasses import dataclass, replace

from bot1_v3_latest.config import AdaptiveEntryConfig, EntryConfig


@dataclass(frozen=True)
class AdaptiveEntryState:
    """Current adaptive entry profile derived from settled paper trades."""

    profile: str
    sample_size: int
    win_rate_pct: float
    avg_pnl_pct: float
    profit_factor: float
    loss_streak: int
    win_streak: int


class AdaptiveEntryRiskManager:
    """Starts safe and only relaxes entry gates within the configured safety cap."""

    def __init__(self, base_entry: EntryConfig, config: AdaptiveEntryConfig) -> None:
        self.base_entry = base_entry
        self.config = config

    def evaluate(self, newest_first_pnls_pct: list[float]) -> AdaptiveEntryState:
        sample = [float(item) for item in newest_first_pnls_pct[: max(1, int(self.config.lookback_trades))]]
        forced_profile = self._forced_profile()
        if not sample or not self.config.enabled:
            return AdaptiveEntryState(forced_profile or "SAFE", len(sample), 0.0, 0.0, 0.0, 0, 0)
        wins = [pnl for pnl in sample if pnl > 0]
        losses = [pnl for pnl in sample if pnl <= 0]
        win_rate = len(wins) / len(sample) * 100.0
        avg_pnl = sum(sample) / len(sample)
        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
        loss_streak = 0
        for pnl in sample:
            if pnl <= 0:
                loss_streak += 1
                continue
            break
        win_streak = 0
        for pnl in sample:
            if pnl > 0:
                win_streak += 1
                continue
            break
        profile = "SAFE"
        if loss_streak >= int(self.config.safe_after_loss_streak):
            profile = "SAFE"
        elif (
            len(sample) >= int(self.config.loose_min_trades)
            and win_rate >= float(self.config.loose_min_win_rate_pct)
            and avg_pnl >= float(self.config.loose_min_avg_pnl_pct)
            and profit_factor >= float(self.config.loose_min_profit_factor)
        ):
            profile = "LOOSE"
        elif (
            len(sample) >= int(self.config.balanced_min_trades)
            and win_rate >= float(self.config.balanced_min_win_rate_pct)
            and avg_pnl >= float(self.config.balanced_min_avg_pnl_pct)
        ):
            profile = "BALANCED"
        if forced_profile:
            profile = self._forced_or_win_streak_profile(forced_profile, win_streak)
        profile = self._clamp_profile(profile)
        return AdaptiveEntryState(profile, len(sample), win_rate, avg_pnl, profit_factor, loss_streak, win_streak)

    def entry_config_for(self, state: AdaptiveEntryState) -> EntryConfig:
        profile = state.profile.upper()
        if profile == "LOOSE":
            return replace(
                self.base_entry,
                jupiter_entry_max_round_trip_loss_pct=self.config.loose_jupiter_entry_max_round_trip_loss_pct,
                pending_entry_max_age_seconds=self.config.loose_pending_entry_max_age_seconds,
                pending_entry_min_probability=self.config.loose_pending_entry_min_probability,
                pending_entry_min_buy_pressure_score=self.config.loose_pending_entry_min_buy_pressure_score,
                pending_entry_min_recent_buy_sell_ratio=self.config.loose_pending_entry_min_recent_buy_sell_ratio,
                tier_a_min_probability=self.config.loose_tier_a_min_probability,
                tier_s_min_probability=self.config.loose_tier_s_min_probability,
                fast_rescue_entry_enabled=self.config.loose_fast_rescue_entry_enabled,
            )
        if profile == "BALANCED":
            return replace(
                self.base_entry,
                jupiter_entry_max_round_trip_loss_pct=self.config.balanced_jupiter_entry_max_round_trip_loss_pct,
                pending_entry_max_age_seconds=self.config.balanced_pending_entry_max_age_seconds,
                pending_entry_min_probability=self.config.balanced_pending_entry_min_probability,
                pending_entry_min_buy_pressure_score=self.config.balanced_pending_entry_min_buy_pressure_score,
                pending_entry_min_recent_buy_sell_ratio=self.config.balanced_pending_entry_min_recent_buy_sell_ratio,
                tier_a_min_probability=self.config.balanced_tier_a_min_probability,
                tier_s_min_probability=self.config.balanced_tier_s_min_probability,
                fast_rescue_entry_enabled=self.config.balanced_fast_rescue_entry_enabled,
            )
        return replace(
            self.base_entry,
            jupiter_entry_max_round_trip_loss_pct=self.config.safe_jupiter_entry_max_round_trip_loss_pct,
            pending_entry_max_age_seconds=self.config.safe_pending_entry_max_age_seconds,
            pending_entry_min_probability=self.config.safe_pending_entry_min_probability,
            pending_entry_min_buy_pressure_score=self.config.safe_pending_entry_min_buy_pressure_score,
            pending_entry_min_recent_buy_sell_ratio=self.config.safe_pending_entry_min_recent_buy_sell_ratio,
            tier_a_min_probability=self.config.safe_tier_a_min_probability,
            tier_s_min_probability=self.config.safe_tier_s_min_probability,
            tier_a_size_usd=self.config.safe_tier_a_size_usd,
            fast_rescue_entry_enabled=self.config.safe_fast_rescue_entry_enabled,
        )

    def _forced_profile(self) -> str | None:
        profile = str(self.config.forced_profile or "").strip().upper()
        if profile in {"SAFE", "BALANCED", "LOOSE"}:
            return profile
        return None

    def _clamp_profile(self, profile: str) -> str:
        profile_order = {"SAFE": 0, "BALANCED": 1, "LOOSE": 2}
        max_profile = str(self.config.max_profile or "BALANCED").strip().upper()
        if max_profile not in profile_order:
            max_profile = "BALANCED"
        profile = str(profile or "SAFE").strip().upper()
        if profile not in profile_order:
            profile = "SAFE"
        if profile_order[profile] > profile_order[max_profile]:
            return max_profile
        return profile

    def _forced_or_win_streak_profile(self, forced_profile: str, win_streak: int) -> str:
        if forced_profile != "SAFE" or not self.config.forced_profile_win_streak_loosen_enabled:
            return forced_profile
        if win_streak >= int(self.config.loose_min_win_streak):
            return "LOOSE"
        if win_streak >= int(self.config.balanced_min_win_streak):
            return "BALANCED"
        return "SAFE"
