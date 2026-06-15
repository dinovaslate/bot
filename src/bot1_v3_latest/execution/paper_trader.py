from __future__ import annotations

from datetime import datetime, timezone
import uuid

from bot1_v3_latest.database.ledger import Ledger
from bot1_v3_latest.models import ExitReason, Position


class PaperTrader:
    """Paper-only executor. It never signs or sends Solana transactions."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.positions: dict[str, Position] = {}

    async def execute_entry(
        self,
        ca: str,
        tier: str,
        entry_price: float,
        size_usd: float,
        decision_id: str | None = None,
        token_amount: float = 0.0,
        execution: dict | None = None,
    ) -> Position:
        position = Position(
            id=uuid.uuid4().hex,
            ca=ca,
            entry_time=datetime.now(timezone.utc),
            entry_price=entry_price,
            entry_size_usd=size_usd,
            tier=tier,
            peak_price=entry_price,
            token_amount=token_amount,
            entry_execution=execution or {},
        )
        self.positions[position.id] = position
        await self.ledger.record_position_open(position, decision_id=decision_id)
        return position

    async def execute_exit(
        self,
        position_id: str,
        exit_price: float,
        reason: ExitReason,
        fraction: float,
        received_usd: float | None = None,
        execution: dict | None = None,
    ) -> dict:
        position = self.positions[position_id]
        sold_fraction = min(max(fraction, 0.0), position.remaining_fraction)
        cost_basis_usd = position.entry_size_usd * sold_fraction
        sold_token_amount = position.token_amount * sold_fraction if position.token_amount > 0 else 0.0
        effective_exit_price = exit_price
        if received_usd is not None and sold_token_amount > 0:
            effective_exit_price = float(received_usd) / sold_token_amount
            pnl_usd = float(received_usd) - cost_basis_usd
            pnl_pct = (pnl_usd / cost_basis_usd * 100.0) if cost_basis_usd > 0 else 0.0
        else:
            pnl_pct = ((exit_price - position.entry_price) / position.entry_price * 100.0) if position.entry_price > 0 else 0.0
            pnl_usd = cost_basis_usd * pnl_pct / 100.0
        position.remaining_fraction = max(0.0, position.remaining_fraction - sold_fraction)
        peak_pct = position.peak_pnl_pct * 100.0 if abs(position.peak_pnl_pct) <= 10 else position.peak_pnl_pct
        peak_capture_pct = (pnl_pct / peak_pct * 100.0) if peak_pct > 0 else 0.0
        execution_payload = execution or {}
        exit_data = {
            "position_id": position_id,
            "tokenAddress": position.ca,
            "ca": position.ca,
            "phase": "EXIT" if position.remaining_fraction <= 0 or reason != ExitReason.PARTIAL_TP else "PARTIAL_TP",
            "exit_price": effective_exit_price,
            "raw_exit_price": exit_price,
            "exit_reason": reason.value,
            "fraction": sold_fraction,
            "sold_token_amount": sold_token_amount,
            "cost_basis_usd": cost_basis_usd,
            "received_usd": received_usd,
            "pnl_pct": pnl_pct,
            "pnlPct": pnl_pct,
            "pnl_usd": pnl_usd,
            "pnlUsd": pnl_usd,
            "peak_price": position.peak_price,
            "peak_pnl_pct": peak_pct,
            "peakPnlPct": peak_pct,
            "peak_capture_pct": peak_capture_pct,
            "peakCapturePct": peak_capture_pct,
            "partial_tps": position.partial_tps_executed,
            "remaining_fraction": position.remaining_fraction,
            "exit_time": datetime.now(timezone.utc).isoformat(),
            "execution": execution_payload,
        }
        if execution_payload:
            exit_data["executionSource"] = execution_payload.get("source")
            exit_data["slippageBps"] = execution_payload.get("slippageBps")
            exit_data["priceImpactPct"] = execution_payload.get("priceImpactPct")
        exit_data.update(_exit_review(reason.value, pnl_usd, pnl_pct, position.remaining_fraction))
        if position.remaining_fraction <= 0 or reason != ExitReason.PARTIAL_TP:
            await self.ledger.record_position_close(position_id, exit_data)
            self.positions.pop(position_id, None)
        else:
            await self.ledger.record_position_open(position)
        return exit_data


def _exit_review(reason: str, pnl_usd: float, pnl_pct: float, remaining_fraction: float) -> dict:
    if pnl_usd > 0:
        if reason == ExitReason.PARTIAL_TP.value:
            review = "RIGHT_TIME_PROFIT_TAKEN"
            note = "Partial TP realized positive PnL."
        elif remaining_fraction <= 0.000001:
            review = "PROFITABLE_FULL_EXIT"
            note = "Position closed with positive PnL."
        else:
            review = "PROFITABLE_PARTIAL_EXIT"
            note = "Partial exit realized positive PnL."
        quality = "GOOD_EXIT"
    elif abs(pnl_usd) <= 1e-12 or abs(pnl_pct) <= 1e-12:
        quality = "NEUTRAL_EXIT"
        review = "BREAKEVEN_EXIT"
        note = "Exit was approximately breakeven."
    else:
        quality = "BAD_EXIT"
        review = "NOT_PROFITABLE_EXIT"
        note = "Exit realized negative PnL."
    return {
        "exitIsProfitable": pnl_usd > 0,
        "exitQuality": quality,
        "exitReview": review,
        "exitReviewReason": note,
    }
