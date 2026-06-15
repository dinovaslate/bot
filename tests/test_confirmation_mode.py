from bot1_v3_latest.config import load_config
from bot1_v3_latest.data_ingestion.telegram_broadcaster import format_decision_message


def test_confirmation_mode_disabled_by_default_config():
    config = load_config('config/development.yaml')
    assert config.confirmation_test_mode.enabled is False
    assert config.confirmation_test_mode.mode == 'CONFIRMATION_ONLY_NO_PAPER_ORDER'


def test_confirmation_decision_message_suppresses_paper_order():
    text = format_decision_message({
        'phase': 'ENTRY',
        'tokenAddress': 'CA111',
        'tier': 'TIER_A',
        'probability': 0.78,
        'reasons': ['healthy retail flow'],
        'testMode': {
            'confirmationOnly': True,
            'wouldEntryAmountUsd': 8.0,
        },
    })
    assert 'ENTRY CONFIRMATION REQUESTED' in text
    assert 'Paper order: <b>SUPPRESSED</b>' in text
    assert '$8.00' in text


def test_decision_message_includes_dexscreener_link_for_real_ca():
    ca = 'So11111111111111111111111111111111111111112'
    text = format_decision_message({
        'phase': 'DECLINE',
        'tokenAddress': ca,
        'tier': 'DECLINE',
        'probability': 0.01,
        'reasons': ['TEST'],
    })

    assert f'https://dexscreener.com/solana/{ca}' in text
