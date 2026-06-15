from pathlib import Path

import pytest

from bot1_v3_latest.config import ConfigError, reject_discord_config
from bot1_v3_latest.data_ingestion.telegram_broadcaster import TelegramBroadcasterAdapter, _error_bridge_payload, _has_real_ca


def test_discord_config_rejected():
    with pytest.raises(ConfigError):
        reject_discord_config({"alerts": {"discord_webhook_url": "x"}})


class ExistingBroadcaster:
    def __init__(self):
        self.payloads = []

    async def send_decision(self, payload):
        self.payloads.append(payload)


@pytest.mark.asyncio
async def test_telegram_adapter_wraps_existing_method():
    from bot1_v3_latest.config import TelegramConfig

    existing = ExistingBroadcaster()
    adapter = TelegramBroadcasterAdapter(TelegramConfig(), existing)
    await adapter.send_decision({"phase": "DECLINE"})
    assert existing.payloads == [{"phase": "DECLINE"}]


def test_error_bridge_payload_uses_real_ca_not_system():
    ca = "2UFnJmiiB3M24ZqgC4XYgzPoDhsTH2vyJS7zysPQpump"
    payload = _error_bridge_payload({
        "ca": ca,
        "positionId": "p1",
        "message": "quote unavailable",
    })

    assert payload["instrument"] == ca
    assert payload["tokenAddress"] == ca
    assert payload["ca"] == ca
    assert _has_real_ca(payload) is True


def test_error_bridge_payload_does_not_bridge_system_as_token():
    payload = _error_bridge_payload({
        "ca": "SYSTEM",
        "message": "system error",
    })

    assert payload["instrument"] == "N/A"
    assert "tokenAddress" not in payload
    assert "ca" not in payload
    assert _has_real_ca(payload) is False
