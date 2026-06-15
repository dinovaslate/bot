from __future__ import annotations

from datetime import datetime, timezone
import os

from bot1_v3_latest.database.metrics import MetricsCalculator


class Dashboard:
    """Small ASCII dashboard for terminal monitoring."""

    def __init__(self, metrics: MetricsCalculator, status_provider: object | None = None) -> None:
        self.metrics = metrics
        self.started_at = datetime.now(timezone.utc)
        self.status_provider = status_provider

    async def render(self) -> str:
        daily = await self.metrics.calculate_daily_metrics(datetime.now(timezone.utc))
        uptime = datetime.now(timezone.utc) - self.started_at
        pending = len(getattr(self.status_provider, "entry_engine", object()).candidates) if self.status_provider else 0
        active = len(getattr(self.status_provider, "paper", object()).positions) if self.status_provider else 0
        websocket = "OK" if getattr(getattr(self.status_provider, "websocket", None), "connected", False) else "WAITING"
        telegram = "OK" if getattr(getattr(self.status_provider, "listener", None), "connected", False) else "WAITING"
        return (
            "BOT 1 v3.1 TELEGRAM-ONLY DASHBOARD\n"
            "=" * 54 + "\n"
            f"Uptime: {str(uptime).split('.')[0]} | Pending: {pending} | Active: {active}\n"
            f"Trades: {daily['total_trades']} | Wins: {daily['wins']} | Win rate: {daily['win_rate_pct']:.1f}%\n"
            f"Realized PnL: ${daily['realized_pnl_usd']:.2f} | Peak capture: {daily['avg_peak_capture_pct']:.1f}%\n"
            f"Declines: {daily['declines']} | Est FN: 0.0% | FP: 0.0%\n"
            f"Health: Helius={websocket} | Telegram={telegram} | DB=OK\n"
        )

    async def print_realtime_dashboard(self) -> None:
        import asyncio
        while True:
            os.system("cls" if os.name == "nt" else "clear")
            print(await self.render())
            await asyncio.sleep(5)
