from __future__ import annotations

import asyncio

import pytest

from bot1_v3_latest.config import HeliusConfig
from bot1_v3_latest.data_ingestion.websocket_manager import HeliusWebSocketManager


class TimeoutThenStopWebSocketManager(HeliusWebSocketManager):
    def __init__(self) -> None:
        super().__init__(HeliusConfig(max_reconnect_backoff_sec=1))
        self.connect_attempts = 0

    async def _connect_once(self) -> None:
        self.connect_attempts += 1
        if self.connect_attempts == 1:
            raise asyncio.TimeoutError("timed out during opening handshake")
        self.running = False

    async def _http_poll_once(self) -> None:
        return None


@pytest.mark.asyncio
async def test_helius_opening_handshake_timeout_retries_instead_of_crashing():
    manager = TimeoutThenStopWebSocketManager()

    await manager.start()

    assert manager.connect_attempts == 2
    assert manager.connected is False
