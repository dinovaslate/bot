from bot1_v3_latest.event_processing.order_flow_analyzer import OrderFlowAnalyzer
from bot1_v3_latest.models import TxType
from tests.helpers import make_tx


def test_diversity_20_equal_wallets():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    snapshot = None
    for i in range(20):
        snapshot = analyzer.add_transaction(make_tx(sender=f"w{i}", amount=1, ts=i * 1_000_000))
    assert snapshot is not None
    assert snapshot.wallet_diversity_score > 0.90
    assert snapshot.whale_concentration_pct == 5.0


def test_diversity_single_wallet():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    for i in range(10):
        snapshot = analyzer.add_transaction(make_tx(sender="whale", amount=1, ts=i * 1_000_000))
    assert snapshot.wallet_diversity_score < 0.05
    assert snapshot.whale_concentration_pct == 100.0
    assert "WHALE_PUMP" in snapshot.suspicious_patterns


def test_velocity_burst_with_diverse_buyers_not_machine():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    for i in range(50):
        snapshot = analyzer.add_transaction(make_tx(sender=f"w{i}", amount=1, ts=i * 20_000))
    assert snapshot.tx_velocity_per_sec > 30
    assert "WHALE_MACHINE" not in snapshot.suspicious_patterns


def test_velocity_burst_machine_with_weak_diversity():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    for i in range(10):
        snapshot = analyzer.add_transaction(make_tx(sender="whale", amount=1, ts=i * 20_000))
    assert snapshot.tx_velocity_per_sec > 30
    assert "WHALE_MACHINE" in snapshot.suspicious_patterns


def test_window_prunes_old_ticks():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    analyzer.add_transaction(make_tx(sender="old", ts=0))
    snapshot = analyzer.add_transaction(make_tx(sender="new", ts=31_000_000))
    assert snapshot.buy_tx_count == 1
    assert snapshot.unique_buy_wallets == 1


def test_price_structure_metrics_track_rolling_peak_risk():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    analyzer.add_transaction(make_tx(sender="w1", ts=0, price=1.0))
    analyzer.add_transaction(make_tx(sender="w2", ts=1_000_000, price=1.5))
    snapshot = analyzer.add_transaction(make_tx(sender="w3", ts=2_000_000, price=2.0))

    assert snapshot.first_price == 1.0
    assert snapshot.current_price == 2.0
    assert snapshot.min_price == 1.0
    assert snapshot.max_price == 2.0
    assert snapshot.rolling_price_change_pct == 100.0
    assert snapshot.price_extension_from_low_pct == 100.0
    assert snapshot.price_pullback_from_high_pct == 0.0
    assert snapshot.price_range_position_pct == 100.0


def test_recent_buy_pressure_detects_absorption_after_volatility():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    analyzer.add_transaction(make_tx(sender="seller1", tx_type=TxType.SELL, amount=1.5, ts=0, price=1.00))
    analyzer.add_transaction(make_tx(sender="seller2", tx_type=TxType.SELL, amount=1.0, ts=1_000_000, price=0.90))
    analyzer.add_transaction(make_tx(sender="buyer1", tx_type=TxType.BUY, amount=1.2, ts=25_000_000, price=0.92))
    analyzer.add_transaction(make_tx(sender="buyer2", tx_type=TxType.BUY, amount=1.1, ts=26_000_000, price=0.95))
    snapshot = analyzer.add_transaction(make_tx(sender="buyer3", tx_type=TxType.BUY, amount=1.0, ts=27_000_000, price=0.98))

    assert snapshot.recent_buy_tx_count == 3
    assert snapshot.recent_sell_tx_count == 0
    assert snapshot.recent_unique_buyers == 3
    assert snapshot.recent_buy_sell_ratio > 1000
    assert snapshot.buy_pressure_score > 0.90
    assert snapshot.buy_pressure_still_present is True


def test_recent_buy_pressure_false_when_recent_sells_dominate():
    analyzer = OrderFlowAnalyzer(window_seconds=30)
    analyzer.add_transaction(make_tx(sender="buyer1", tx_type=TxType.BUY, amount=2.0, ts=0, price=1.00))
    analyzer.add_transaction(make_tx(sender="buyer2", tx_type=TxType.BUY, amount=2.0, ts=1_000_000, price=1.05))
    analyzer.add_transaction(make_tx(sender="seller1", tx_type=TxType.SELL, amount=1.5, ts=25_000_000, price=0.98))
    analyzer.add_transaction(make_tx(sender="seller2", tx_type=TxType.SELL, amount=1.2, ts=26_000_000, price=0.94))
    snapshot = analyzer.add_transaction(make_tx(sender="seller3", tx_type=TxType.SELL, amount=1.0, ts=27_000_000, price=0.90))

    assert snapshot.recent_buy_tx_count == 0
    assert snapshot.recent_sell_tx_count == 3
    assert snapshot.buy_pressure_score < 0.20
    assert snapshot.buy_pressure_still_present is False
