import asyncio

from bot1_v3_latest.data_ingestion.telegram_broadcaster import format_trade_message
from bot1_v3_latest.database.ledger import Ledger
from bot1_v3_latest.database.schema import init_db
from bot1_v3_latest.execution.paper_trader import PaperTrader
from bot1_v3_latest.models import ExitReason


def test_paper_trader_marks_profitable_exit_quality(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    init_db(str(db_path))
    trader = PaperTrader(Ledger(str(db_path)))

    position = asyncio.run(trader.execute_entry("CA111", "TIER_A", 1.0, 10.0))
    result = asyncio.run(trader.execute_exit(position.id, 1.2, ExitReason.PARTIAL_TP, 0.5))

    assert result["exitIsProfitable"] is True
    assert result["exitQuality"] == "GOOD_EXIT"
    assert result["exitReview"] == "RIGHT_TIME_PROFIT_TAKEN"

    text = format_trade_message(result)

    assert "BOT1 | PARTIAL TP" in text
    assert "exit profitable YES" in text
    assert "exit quality GOOD_EXIT" in text
    assert "RIGHT_TIME_PROFIT_TAKEN" in text


def test_paper_trader_marks_loss_exit_quality(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    init_db(str(db_path))
    trader = PaperTrader(Ledger(str(db_path)))

    position = asyncio.run(trader.execute_entry("CA111", "TIER_A", 1.0, 10.0))
    result = asyncio.run(trader.execute_exit(position.id, 0.9, ExitReason.STOP_LOSS, 1.0))

    assert result["exitIsProfitable"] is False
    assert result["exitQuality"] == "BAD_EXIT"
    assert result["exitReview"] == "NOT_PROFITABLE_EXIT"

    text = format_trade_message(result)

    assert "BOT1 | PAPER EXIT CLOSED" in text
    assert "exit profitable NO" in text
    assert "exit quality BAD_EXIT" in text
    assert "NOT_PROFITABLE_EXIT" in text


def test_trade_message_includes_dexscreener_link_for_real_ca():
    ca = "So11111111111111111111111111111111111111112"

    text = format_trade_message({
        "phase": "ENTRY",
        "ca": ca,
        "tier": "TIER_S",
        "entryPriceUsd": 0.001,
        "entryAmountUsd": 20.0,
    })

    assert f"https://dexscreener.com/solana/{ca}" in text


def test_paper_trader_uses_jupiter_received_usd_for_pnl(tmp_path):
    db_path = tmp_path / "bot1.sqlite"
    init_db(str(db_path))
    trader = PaperTrader(Ledger(str(db_path)))

    position = asyncio.run(trader.execute_entry(
        "CA111",
        "TIER_A",
        1.1111111111,
        10.0,
        token_amount=9.0,
        execution={"source": "JUPITER_QUOTE_USDC_TO_TOKEN_THRESHOLD", "slippageBps": 300},
    ))
    result = asyncio.run(trader.execute_exit(
        position.id,
        1.2,
        ExitReason.PARTIAL_TP,
        0.5,
        received_usd=5.20,
        execution={
            "source": "JUPITER_QUOTE_TOKEN_TO_USDC_EXPECTED",
            "slippageBps": 300,
            "priceImpactPct": 1.2,
            "otherAmountThreshold": 5.04,
        },
    ))

    assert result["cost_basis_usd"] == 5.0
    assert result["received_usd"] == 5.20
    assert round(result["pnlUsd"], 6) == 0.2
    assert round(result["pnlPct"], 6) == 4.0
    assert round(result["exit_price"], 6) == round(5.20 / 4.5, 6)

    text = format_trade_message(result)

    assert "BOT1 | PARTIAL TP" in text
    assert "💰 Paper PnL: $0.2000 (4.0000%)" in text
    assert "exit profitable YES" in text
    assert "exit quality GOOD_EXIT" in text
    assert "No real order was submitted." in text
    assert "PnL source" not in text
    assert "Worst acceptable quote" not in text
