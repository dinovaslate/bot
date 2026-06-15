from __future__ import annotations

from datetime import datetime, timezone

from bot1_v3_latest.models import Transaction, TxType


def make_tx(ca="CA111111111111111111111111111111111111111", sender="wallet", tx_type=TxType.BUY, amount=1.0, ts=0, price=1.0, impact=0.0):
    return Transaction(
        ca=ca,
        tx_hash=f"tx-{sender}-{ts}",
        timestamp_us=ts,
        sender=sender,
        tx_type=tx_type,
        amount_in=amount,
        amount_out=amount / price if price else amount,
        price=price,
        price_impact_pct=impact,
    )
