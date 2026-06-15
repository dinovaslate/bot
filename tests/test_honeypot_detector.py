from datetime import datetime, timezone

from bot1_v3_latest.event_processing.honeypot_detector import HoneypotPatternDetector
from bot1_v3_latest.models import OrderFlowSnapshot, TxType
from tests.helpers import make_tx


def test_whale_pump_detected():
    txs = [
        make_tx(sender="whale", amount=2, ts=1),
        make_tx(sender="whale", amount=2, ts=2),
        make_tx(sender="whale", amount=2, ts=3),
        make_tx(sender="whale", amount=2, ts=4),
        make_tx(sender="retail", amount=1, ts=5),
    ]
    snapshot = OrderFlowSnapshot(datetime.now(timezone.utc), tx_velocity_per_sec=1)
    assert "WHALE_PUMP" in HoneypotPatternDetector().detect(txs, snapshot)


def test_single_early_buy_not_whale_pump():
    txs = [make_tx(sender="whale", amount=7, ts=1)]
    snapshot = OrderFlowSnapshot(datetime.now(timezone.utc), tx_velocity_per_sec=1)
    assert "WHALE_PUMP" not in HoneypotPatternDetector().detect(txs, snapshot)


def test_insider_dump_detected():
    sell = make_tx(sender="dev", tx_type=TxType.SELL, amount=10, ts=1)
    object.__setattr__(sell, "is_dev_wallet", True)
    snapshot = OrderFlowSnapshot(datetime.now(timezone.utc), tx_velocity_per_sec=1)
    assert "INSIDER_DUMP" in HoneypotPatternDetector().detect([sell], snapshot)


def test_sybil_attack_detected():
    txs = [
        make_tx(sender="a", amount=4, ts=1),
        make_tx(sender="a", amount=4, ts=2),
        make_tx(sender="a", amount=4, ts=3),
        make_tx(sender="b", amount=0.5, ts=4),
        make_tx(sender="c", amount=0.5, ts=5),
    ]
    snapshot = OrderFlowSnapshot(datetime.now(timezone.utc), tx_velocity_per_sec=1)
    patterns = HoneypotPatternDetector().detect(txs, snapshot)
    assert "SYBIL_ATTACK" in patterns
