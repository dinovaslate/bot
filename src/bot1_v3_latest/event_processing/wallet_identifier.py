from __future__ import annotations

import aiosqlite

from bot1_v3_latest.models import DexScreenerPair, WalletType


class WalletIdentifier:
    """SQLite-backed wallet type resolver with safe placeholders for future quality scoring."""

    def __init__(self, sqlite_path: str) -> None:
        self.sqlite_path = sqlite_path

    async def identify(self, wallet: str, dex_pair: DexScreenerPair | None = None) -> WalletType:
        if dex_pair and dex_pair.creator_wallet and wallet == dex_pair.creator_wallet:
            return WalletType.INSIDER
        async with aiosqlite.connect(self.sqlite_path) as db:
            await db.execute(
                "CREATE TABLE IF NOT EXISTS wallet_clusters (wallet TEXT PRIMARY KEY, wallet_type TEXT, quality_score FLOAT DEFAULT 0)"
            )
            cursor = await db.execute("SELECT wallet_type, quality_score FROM wallet_clusters WHERE wallet = ?", (wallet,))
            row = await cursor.fetchone()
        if not row:
            return WalletType.RETAIL
        wallet_type, quality_score = row
        if wallet_type == WalletType.RUG_ARTIST.value:
            return WalletType.RUG_ARTIST
        if wallet_type == WalletType.SMART_MONEY.value and float(quality_score or 0) > 70:
            return WalletType.SMART_MONEY
        if wallet_type == WalletType.INSIDER.value:
            return WalletType.INSIDER
        return WalletType.RETAIL

    async def score_wallet(self, wallet: str) -> float:
        """Placeholder for wallet PnL quality scoring; returns neutral until real history API is added."""
        return 50.0
