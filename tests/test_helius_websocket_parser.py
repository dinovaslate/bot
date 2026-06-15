from bot1_v3_latest.data_ingestion.websocket_manager import HeliusTransactionParser
from bot1_v3_latest.models import TxType


CA = "CA111111111111111111111111111111111111111"
WALLET = "wallet111111111111111111111111111111111111"


def test_parse_tracked_buy_from_get_transaction_result():
    parser = HeliusTransactionParser()
    tx = parser.parse_transaction(_tx_result(token_pre=0, token_post=100, sol_pre=10, sol_post=9), tracked_ca=CA)

    assert tx is not None
    assert tx.ca == CA
    assert tx.sender == WALLET
    assert tx.tx_type == TxType.BUY
    assert tx.amount_in == 1.0
    assert tx.amount_out == 100.0


def test_parse_tracked_sell_from_get_transaction_result():
    parser = HeliusTransactionParser()
    tx = parser.parse_transaction(_tx_result(token_pre=100, token_post=40, sol_pre=9, sol_post=9.6), tracked_ca=CA)

    assert tx is not None
    assert tx.tx_type == TxType.SELL
    assert round(tx.amount_in, 6) == 0.6
    assert tx.amount_out == 60.0


def _tx_result(token_pre: float, token_post: float, sol_pre: float, sol_post: float) -> dict:
    return {
        "transaction": {
            "signatures": ["sig111"],
            "message": {
                "accountKeys": [{"pubkey": WALLET}],
                "instructions": [],
            },
        },
        "meta": {
            "preBalances": [int(sol_pre * 1_000_000_000)],
            "postBalances": [int(sol_post * 1_000_000_000)],
            "preTokenBalances": [_token_balance(token_pre)],
            "postTokenBalances": [_token_balance(token_post)],
        },
        "blockTime": 1_700_000_000,
    }


def _token_balance(amount: float) -> dict:
    return {
        "owner": WALLET,
        "mint": CA,
        "uiTokenAmount": {
            "uiAmount": amount,
            "decimals": 6,
            "amount": str(int(amount * 1_000_000)),
        },
    }
