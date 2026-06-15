from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
import os

from dotenv import load_dotenv
import yaml


class ConfigError(ValueError):
    """Raised when configuration is invalid or unsafe."""


FORBIDDEN_CONFIG_KEYS = {"discord", "discord_webhook_url", "discordWebhookUrl", "DISCORD_WEBHOOK_URL"}


@dataclass(frozen=True)
class HeliusConfig:
    api_key_env: str = "HELIUS_API_KEY"
    websocket_base_url: str = "wss://mainnet.helius-rpc.com"
    http_base_url: str = "https://mainnet.helius-rpc.com"
    max_reconnect_backoff_sec: int = 30
    websocket_ping_interval_sec: float = 30.0
    websocket_ping_timeout_sec: float = 60.0

    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env)


@dataclass(frozen=True)
class TelegramConfig:
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    chat_id_env: str = "TELEGRAM_CHAT_ID"
    source_channel_ids: list[str] = field(default_factory=list)
    source_channel_usernames: list[str] = field(default_factory=list)
    poll_interval_sec: float = 2.0
    public_preview_posts_per_cycle: int = 5
    ignore_existing_on_start: bool = True
    use_old_public_preview_bridge: bool = True
    use_old_broadcaster_bridge: bool = True
    old_repo_path: str = "../obsidian-oversight-transfer-20260607-124012"
    old_scraper_bridge_script: str = "scripts/old_telegram_scrape.js"
    old_broadcaster_bridge_script: str = "scripts/old_telegram_notify.js"
    old_bridge_timeout_sec: float = 20.0
    seen_posts_path: str = ".local-data/telegram_seen_posts.json"
    parse_mode: str = "HTML"
    disable_web_page_preview: bool = True

    def bot_token(self) -> str | None:
        return os.getenv(self.bot_token_env)

    def chat_id(self) -> str | None:
        return os.getenv(self.chat_id_env)


@dataclass(frozen=True)
class StorageConfig:
    sqlite_path: str = ".local-data/bot1_v3_latest.sqlite"
    shared_equity_path: str = "../.local-data/shared_paper_equity.sqlite"


@dataclass(frozen=True)
class EntryConfig:
    tier_s_min_probability: float = 0.85
    tier_a_min_probability: float = 0.70
    tier_b_min_probability: float = 0.55
    tier_s_size_usd: float = 20.0
    tier_a_size_usd: float = 8.0
    tier_b_size_usd: float = 0.0
    max_pending_candidates: int = 50
    min_liquidity_usd: float = 5000.0
    max_honeypot_score: float = 0.70
    max_whale_concentration_pct: float = 50.0
    tier_a_confirmation_seconds: int = 20
    tier_a_min_consecutive_ticks: int = 3
    entry_min_buy_sell_ratio: float = 1.10
    entry_quality_min_ticks: int = 6
    entry_sell_pressure_cooldown_ticks: int = 0
    entry_max_tick_age_seconds: float = 0.0
    entry_buy_pressure_override_enabled: bool = True
    entry_buy_pressure_override_min_score: float = 0.62
    entry_buy_pressure_override_min_recent_ratio: float = 1.20
    entry_buy_pressure_override_min_recent_buyers: int = 3
    candidate_timeout_seconds: int = 120
    anti_chase_enabled: bool = True
    anti_chase_min_ticks: int = 4
    anti_chase_max_range_position_pct: float = 85.0
    anti_chase_min_pullback_from_high_pct: float = 4.0
    anti_chase_max_extension_from_low_pct: float = 75.0
    anti_chase_max_rolling_return_pct: float = 80.0
    anti_chase_max_price_impact_pct: float = 12.0
    tier_s_peak_gate_enabled: bool = True
    tier_s_peak_gate_min_ticks: int = 4
    tier_s_peak_gate_max_range_position_pct: float = 90.0
    tier_s_peak_gate_min_pullback_pct: float = 2.0
    tier_s_peak_gate_reclaim_from_high_pct: float = 1.25
    tier_s_peak_gate_max_unconfirmed_extension_pct: float = 35.0
    tier_s_peak_gate_min_buy_sell_ratio: float = 1.25
    tier_s_peak_gate_breakout_enabled: bool = True
    tier_s_peak_gate_breakout_min_gate_ticks: int = 2
    tier_s_peak_gate_breakout_min_buy_sell_ratio: float = 3.0
    tier_s_peak_gate_breakout_min_unique_buyers: int = 6
    tier_s_peak_gate_breakout_max_whale_concentration_pct: float = 30.0
    tier_s_peak_gate_breakout_max_pullback_pct: float = 0.75
    tier_s_peak_gate_breakout_max_price_impact_pct: float = 8.0
    tier_s_peak_gate_breakout_max_tx_velocity: float = 25.0
    rescue_enabled: bool = True
    fast_rescue_entry_enabled: bool = True
    rescue_window_seconds: int = 480
    rescue_min_probability: float = 0.55
    rescue_min_probability_jump: float = 0.12
    rescue_min_ticks: int = 4
    rescue_min_buy_tx_count: int = 3
    rescue_min_unique_buyers: int = 3
    rescue_min_buy_sell_ratio: float = 1.25
    rescue_max_whale_concentration_pct: float = 65.0
    rescue_max_honeypot_score: float = 0.70
    rescue_max_price_impact_pct: float = 18.0
    strict_rescue_entry_enabled: bool = False
    strict_rescue_requires_tier_s: bool = True
    strict_rescue_max_attempts: int = 1
    strict_rescue_size_multiplier: float = 0.50
    strict_rescue_min_buy_pressure_score: float = 0.62
    strict_rescue_min_recent_buy_sell_ratio: float = 1.20
    strict_rescue_min_recent_unique_buyers: int = 3
    strict_rescue_max_pullback_from_high_pct: float = 12.0
    jupiter_entry_gate_enabled: bool = True
    jupiter_entry_max_round_trip_loss_pct: float = 0.04
    jupiter_entry_max_price_impact_pct: float = 2.0
    jupiter_entry_max_dex_premium_pct: float = 0.25
    jupiter_entry_quote_check_interval_sec: float = 1.0
    pending_entry_max_age_seconds: int = 20
    pending_entry_revalidate_enabled: bool = True
    pending_entry_min_probability: float = 0.70
    pending_entry_max_probability_drop: float = 0.05
    pending_entry_min_buy_pressure_score: float = 0.55
    pending_entry_min_recent_buy_sell_ratio: float = 1.05
    pending_entry_min_recent_unique_buyers: int = 2
    pending_entry_max_whale_concentration_pct: float = 45.0
    pending_entry_max_honeypot_score: float = 0.45
    pending_entry_max_price_impact_pct: float = 10.0
    pending_entry_max_pullback_from_high_pct: float = 12.0
    pending_entry_max_tick_age_seconds: float = 0.0
    stop_loss_reentry_cooldown_minutes: int = 60


@dataclass(frozen=True)
class ConfirmationTestConfig:
    enabled: bool = False
    mode: str = "CONFIRMATION_ONLY_NO_PAPER_ORDER"
    reason: str = "BOT1_CONFIRMATION_TEST_MODE_NO_PAPER_ORDER"
    paper_order_suppressed: bool = True


@dataclass(frozen=True)
class PartialTakeProfitRule:
    pnl_pct: float
    sell_fraction: float


@dataclass(frozen=True)
class ExitConfig:
    stop_loss_pct: float = -0.06
    stop_loss_min_hold_seconds: float = 8.0
    stop_loss_severe_pct: float = -0.08
    timeout_minutes: int = 10
    soft_exit_probability: float = 0.40
    soft_exit_min_pnl_pct: float = 0.30
    paper_price_poll_interval_sec: float = 5.0
    tick_exit_monitor_enabled: bool = True
    tick_exit_min_sol_amount: float = 0.01
    profit_grab_enabled: bool = True
    profit_grab_min_pnl_pct: float = 0.05
    profit_grab_requires_exit_pressure: bool = True
    trailing_profit_exit_enabled: bool = True
    trailing_profit_min_peak_pct: float = 0.12
    trailing_profit_max_drawdown_pct: float = 0.06
    trailing_profit_min_current_pnl_pct: float = 0.04
    dynamic_profit_grab_enabled: bool = True
    dynamic_profit_grab_step_pct: float = 0.025
    dynamic_profit_grab_max_pnl_pct: float = 0.15
    dynamic_profit_grab_lookback_trades: int = 12
    profit_grab_momentum_probability: float = 0.55
    profit_grab_sell_volume_ratio: float = 1.10
    moonshot_mode_enabled: bool = False
    moonshot_protect_trigger_pct: float = 0.15
    moonshot_protect_sell_fraction: float = 0.20
    moonshot_breakeven_buffer_pct: float = 0.01
    moonshot_breakeven_lock_enabled: bool = True
    moonshot_runner_min_peak_pct: float = 0.30
    moonshot_runner_trailing_drawdown_pct: float = 0.25
    moonshot_big_runner_min_peak_pct: float = 1.00
    moonshot_big_runner_trailing_drawdown_pct: float = 0.40
    moonshot_min_current_pnl_pct: float = 0.02
    moonshot_sell_pressure_exit_enabled: bool = True
    moonshot_momentum_exit_enabled: bool = True
    moonshot_protected_timeout_minutes: int = 60
    moonshot_protected_stop_loss_pct: float = -0.09
    moonshot_protected_stop_loss_severe_pct: float = -0.12
    buy_pressure_guard_enabled: bool = True
    buy_pressure_guard_min_score: float = 0.62
    buy_pressure_guard_min_recent_ratio: float = 1.20
    buy_pressure_guard_min_recent_buyers: int = 3
    buy_pressure_guard_large_dump_override_ratio: float = 1.80
    jupiter_profit_exit_guard_enabled: bool = True
    jupiter_profit_exit_min_net_pnl_pct: float = 0.0
    jupiter_stop_loss_confirm_enabled: bool = True
    jupiter_stop_loss_min_hold_guard_enabled: bool = True
    jupiter_skip_profitable_stop_loss: bool = True
    direct_price_min_entry_ratio: float = 0.10
    direct_price_max_entry_ratio: float = 10.0
    partial_take_profits: list[PartialTakeProfitRule] = field(default_factory=lambda: [
        PartialTakeProfitRule(0.35, 0.25),
        PartialTakeProfitRule(0.75, 0.25),
        PartialTakeProfitRule(1.50, 0.25),
    ])


@dataclass(frozen=True)
class OrderFlowConfig:
    monitoring_window_seconds: int = 30
    whale_machine_velocity_per_sec: float = 30.0


@dataclass(frozen=True)
class AutoGradingConfig:
    enabled: bool = True
    min_outcome_age_seconds: int = 3600
    observation_interval_seconds: int = 30
    cycle_interval_seconds: int = 30
    max_records_per_cycle: int = 12
    max_tracking_age_seconds: int = 7200
    entry_success_peak_pct: float = 0.0
    decline_false_negative_peak_pct: float = 20.0
    broadcast_grades: bool = True
    max_broadcast_grades_per_cycle: int = 4
    grade_existing_decisions_on_start: bool = False


@dataclass(frozen=True)
class AdaptiveEntryConfig:
    """Paper-performance based entry safety profile.

    PnL thresholds are percentage points (for example 1.0 means +1%).
    Round-trip loss settings follow EntryConfig and are decimal fractions
    (for example 0.02 means 2%).
    """

    enabled: bool = True
    forced_profile: str = ""
    forced_profile_win_streak_loosen_enabled: bool = False
    max_profile: str = "BALANCED"
    refresh_interval_seconds: int = 60
    lookback_trades: int = 10
    safe_after_loss_streak: int = 2
    loss_streak_entry_pause_enabled: bool = True
    loss_streak_entry_pause_after_losses: int = 2
    loss_streak_entry_pause_minutes: int = 45
    balanced_min_win_streak: int = 2
    loose_min_win_streak: int = 4
    balanced_min_trades: int = 4
    balanced_min_win_rate_pct: float = 55.0
    balanced_min_avg_pnl_pct: float = 0.50
    loose_min_trades: int = 8
    loose_min_win_rate_pct: float = 62.0
    loose_min_avg_pnl_pct: float = 1.50
    loose_min_profit_factor: float = 1.40
    safe_jupiter_entry_max_round_trip_loss_pct: float = 0.02
    balanced_jupiter_entry_max_round_trip_loss_pct: float = 0.025
    loose_jupiter_entry_max_round_trip_loss_pct: float = 0.03
    safe_pending_entry_max_age_seconds: int = 20
    balanced_pending_entry_max_age_seconds: int = 25
    loose_pending_entry_max_age_seconds: int = 30
    safe_pending_entry_min_probability: float = 0.72
    balanced_pending_entry_min_probability: float = 0.70
    loose_pending_entry_min_probability: float = 0.68
    safe_pending_entry_min_buy_pressure_score: float = 0.60
    balanced_pending_entry_min_buy_pressure_score: float = 0.55
    loose_pending_entry_min_buy_pressure_score: float = 0.52
    safe_pending_entry_min_recent_buy_sell_ratio: float = 1.15
    balanced_pending_entry_min_recent_buy_sell_ratio: float = 1.05
    loose_pending_entry_min_recent_buy_sell_ratio: float = 1.00
    safe_tier_a_min_probability: float = 0.72
    balanced_tier_a_min_probability: float = 0.70
    loose_tier_a_min_probability: float = 0.68
    safe_tier_s_min_probability: float = 0.86
    balanced_tier_s_min_probability: float = 0.85
    loose_tier_s_min_probability: float = 0.84
    safe_tier_a_size_usd: float = 0.0
    safe_fast_rescue_entry_enabled: bool = False
    balanced_fast_rescue_entry_enabled: bool = False
    loose_fast_rescue_entry_enabled: bool = False


@dataclass(frozen=True)
class GoPlusConfig:
    app_key_env: str = "GOPLUS_APP_KEY"
    app_secret_env: str = "GOPLUS_APP_SECRET"

    def app_key(self) -> str | None:
        return os.getenv(self.app_key_env)

    def app_secret(self) -> str | None:
        return os.getenv(self.app_secret_env)


@dataclass(frozen=True)
class JupiterConfig:
    api_key_env: str = "JUPITER_API_KEY"
    quote_url: str = "https://api.jup.ag/swap/v1/quote"
    enabled: bool = True
    slippage_bps: int = 300
    restrict_intermediate_tokens: bool = True
    timeout_sec: float = 8.0
    min_request_interval_sec: float = 0.45
    rate_limit_cooldown_sec: float = 8.0
    usdc_mint: str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    usdc_decimals: int = 6
    use_other_amount_threshold_for_paper: bool = False

    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env)


@dataclass(frozen=True)
class BotConfig:
    environment: str = "development"
    helius: HeliusConfig = field(default_factory=HeliusConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    entry: EntryConfig = field(default_factory=EntryConfig)
    confirmation_test_mode: ConfirmationTestConfig = field(default_factory=ConfirmationTestConfig)
    exit: ExitConfig = field(default_factory=ExitConfig)
    order_flow: OrderFlowConfig = field(default_factory=OrderFlowConfig)
    auto_grading: AutoGradingConfig = field(default_factory=AutoGradingConfig)
    adaptive_entry: AdaptiveEntryConfig = field(default_factory=AdaptiveEntryConfig)
    goplus: GoPlusConfig = field(default_factory=GoPlusConfig)
    jupiter: JupiterConfig = field(default_factory=JupiterConfig)


def load_config(path: str | Path, env_path: str | Path | None = None) -> BotConfig:
    """Load YAML config and local environment while rejecting Discord settings."""
    project_root = Path(path).resolve().parent.parent
    default_env = project_root / ".env.local"
    load_dotenv(default_env if env_path is None else env_path, override=True)
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    reject_discord_config(raw)
    return BotConfig(
        environment=str(raw.get("environment", "development")),
        helius=HeliusConfig(**(raw.get("helius") or {})),
        telegram=TelegramConfig(**(raw.get("telegram") or {})),
        storage=StorageConfig(**(raw.get("storage") or {})),
        entry=EntryConfig(**(raw.get("entry") or {})),
        confirmation_test_mode=ConfirmationTestConfig(**(raw.get("confirmation_test_mode") or {})),
        exit=_parse_exit(raw.get("exit") or {}),
        order_flow=OrderFlowConfig(**(raw.get("order_flow") or {})),
        auto_grading=AutoGradingConfig(**(raw.get("auto_grading") or {})),
        adaptive_entry=AdaptiveEntryConfig(**(raw.get("adaptive_entry") or {})),
        goplus=GoPlusConfig(**(raw.get("goplus") or {})),
        jupiter=JupiterConfig(**(raw.get("jupiter") or {})),
    )


def reject_discord_config(value: Any, path: str = "config") -> None:
    """Hard-fail if any Discord key appears anywhere in config."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            if key_text in FORBIDDEN_CONFIG_KEYS or key_text.lower().startswith("discord"):
                raise ConfigError(f"Discord is forbidden in Bot1 v3 Telegram-only config: {path}.{key_text}")
            reject_discord_config(child, f"{path}.{key_text}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            reject_discord_config(child, f"{path}[{index}]")


def _parse_exit(raw: dict[str, Any]) -> ExitConfig:
    rules = [PartialTakeProfitRule(**item) for item in raw.get("partial_take_profits", [])]
    clean = {k: v for k, v in raw.items() if k != "partial_take_profits"}
    return ExitConfig(**clean, partial_take_profits=rules or ExitConfig().partial_take_profits)

