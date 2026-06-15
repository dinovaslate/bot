from __future__ import annotations

from datetime import datetime, timezone

from bot1_v3_latest.config import ExitConfig
from bot1_v3_latest.models import ExitReason, ExitSignal, MomentumScore, Position


class PositionMonitor:
    """Applies partial TP, stop loss, soft momentum exit, and timeout rules."""

    def __init__(self, config: ExitConfig) -> None:
        self.config = config
        self.positions: dict[str, Position] = {}

    def add_position(self, position: Position) -> None:
        position.peak_price = max(position.peak_price, position.entry_price)
        self.positions[position.id] = position

    def on_price_update(
        self,
        position_id: str,
        price: float,
        momentum: MomentumScore | None = None,
        sell_pressure_exit: bool = False,
        profit_grab_min_pnl_pct: float | None = None,
    ) -> ExitSignal | None:
        position = self.positions[position_id]
        pnl_pct = (price - position.entry_price) / position.entry_price if position.entry_price > 0 else 0.0
        min_profit_grab = (
            self.config.profit_grab_min_pnl_pct
            if profit_grab_min_pnl_pct is None
            else max(0.0, float(profit_grab_min_pnl_pct))
        )
        if price > position.peak_price:
            position.peak_price = price
            position.peak_pnl_pct = pnl_pct
        moonshot_protected = self._is_moonshot_protected(position)
        stop_loss_pct = self.config.stop_loss_pct
        stop_loss_severe_pct = self.config.stop_loss_severe_pct
        if moonshot_protected:
            stop_loss_pct = self.config.moonshot_protected_stop_loss_pct
            stop_loss_severe_pct = self.config.moonshot_protected_stop_loss_severe_pct
        if pnl_pct <= stop_loss_pct:
            age_sec = (datetime.now(timezone.utc) - position.entry_time).total_seconds()
            if age_sec < self.config.stop_loss_min_hold_seconds and pnl_pct > stop_loss_severe_pct:
                return None
            return ExitSignal(ExitReason.STOP_LOSS, position.remaining_fraction, price, "STOP_LOSS_HIT")
        if self.config.moonshot_mode_enabled:
            signal = self._moonshot_exit_signal(position, price, pnl_pct, momentum, sell_pressure_exit)
            if signal is not None:
                return signal
        elif self.config.trailing_profit_exit_enabled and position.peak_price > 0:
            peak_pnl_pct = position.peak_pnl_pct
            drawdown_from_peak = (position.peak_price - price) / position.peak_price
            if (
                peak_pnl_pct >= self.config.trailing_profit_min_peak_pct
                and drawdown_from_peak >= self.config.trailing_profit_max_drawdown_pct
                and pnl_pct >= self.config.trailing_profit_min_current_pnl_pct
            ):
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "TRAILING_PROFIT_PROTECT")
        if not self.config.moonshot_mode_enabled and self.config.profit_grab_enabled and pnl_pct > 0 and pnl_pct + 1e-12 >= min_profit_grab:
            momentum_faded = momentum is not None and momentum.probability < self.config.profit_grab_momentum_probability
            if not self.config.profit_grab_requires_exit_pressure:
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "IMMEDIATE_PROFIT_GRAB")
            if sell_pressure_exit or momentum_faded:
                note = "SELL_PRESSURE_PROFIT_GRAB" if sell_pressure_exit else "MOMENTUM_PROFIT_GRAB"
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, note)
        for rule in self.config.partial_take_profits:
            key = f"tp_{rule.pnl_pct:g}"
            if pnl_pct + 1e-12 >= rule.pnl_pct and key not in {item.get("key") for item in position.partial_tps_executed}:
                fraction = min(rule.sell_fraction, position.remaining_fraction)
                position.partial_tps_executed.append({"key": key, "pnl_pct": pnl_pct, "price": price, "fraction": fraction})
                return ExitSignal(ExitReason.PARTIAL_TP, fraction, price, key)
        if (
            not moonshot_protected
            and momentum
            and pnl_pct >= self.config.soft_exit_min_pnl_pct
            and momentum.probability < self.config.soft_exit_probability
        ):
            return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOMENTUM_FADED")
        age_min = (datetime.now(timezone.utc) - position.entry_time).total_seconds() / 60
        timeout_minutes = self.config.timeout_minutes
        if moonshot_protected:
            timeout_minutes = self.config.moonshot_protected_timeout_minutes
        if timeout_minutes > 0 and age_min >= timeout_minutes:
            return ExitSignal(ExitReason.TIMEOUT, position.remaining_fraction, price, "TIMEOUT_EXIT")
        return None

    def _moonshot_exit_signal(
        self,
        position: Position,
        price: float,
        pnl_pct: float,
        momentum: MomentumScore | None,
        sell_pressure_exit: bool,
    ) -> ExitSignal | None:
        protect_key = self._moonshot_protect_key()
        executed_keys = {item.get("key") for item in position.partial_tps_executed}
        protected = protect_key in executed_keys
        if not protected and pnl_pct + 1e-12 >= self.config.moonshot_protect_trigger_pct:
            fraction = min(self.config.moonshot_protect_sell_fraction, position.remaining_fraction)
            position.partial_tps_executed.append(
                {
                    "key": protect_key,
                    "pnl_pct": pnl_pct,
                    "price": price,
                    "fraction": fraction,
                }
            )
            return ExitSignal(ExitReason.PARTIAL_TP, fraction, price, protect_key)
        if not protected:
            return None

        if self.config.moonshot_breakeven_lock_enabled and pnl_pct <= self.config.moonshot_breakeven_buffer_pct:
            return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOONSHOT_BREAKEVEN_LOCK")

        drawdown_from_peak = (position.peak_price - price) / position.peak_price if position.peak_price > 0 else 0.0
        if position.peak_pnl_pct >= self.config.moonshot_big_runner_min_peak_pct:
            if (
                drawdown_from_peak >= self.config.moonshot_big_runner_trailing_drawdown_pct
                and pnl_pct >= self.config.moonshot_min_current_pnl_pct
            ):
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOONSHOT_BIG_RUNNER_TRAIL")
        elif position.peak_pnl_pct >= self.config.moonshot_runner_min_peak_pct:
            if (
                drawdown_from_peak >= self.config.moonshot_runner_trailing_drawdown_pct
                and pnl_pct >= self.config.moonshot_min_current_pnl_pct
            ):
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOONSHOT_RUNNER_TRAIL")

        if pnl_pct >= self.config.moonshot_min_current_pnl_pct:
            momentum_faded = momentum is not None and momentum.probability < self.config.profit_grab_momentum_probability
            if self.config.moonshot_sell_pressure_exit_enabled and sell_pressure_exit:
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOONSHOT_SELL_PRESSURE_EXIT")
            if self.config.moonshot_momentum_exit_enabled and momentum_faded:
                return ExitSignal(ExitReason.SOFT_EXIT, position.remaining_fraction, price, "MOONSHOT_MOMENTUM_EXIT")
        return None

    def _moonshot_protect_key(self) -> str:
        return f"moonshot_protect_{self.config.moonshot_protect_trigger_pct:g}"

    def _is_moonshot_protected(self, position: Position) -> bool:
        if not self.config.moonshot_mode_enabled:
            return False
        protect_key = self._moonshot_protect_key()
        return protect_key in {item.get("key") for item in position.partial_tps_executed}

    def remove(self, position_id: str) -> None:
        self.positions.pop(position_id, None)
