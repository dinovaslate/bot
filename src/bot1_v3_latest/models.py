from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class TxType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class WalletType(str, Enum):
    RETAIL = "RETAIL"
    SMART_MONEY = "SMART_MONEY"
    INSIDER = "INSIDER"
    RUG_ARTIST = "RUG_ARTIST"


class CandidateTier(str, Enum):
    TIER_S = "TIER_S"
    TIER_A = "TIER_A"
    TIER_B = "TIER_B"
    DECLINE = "DECLINE"


class ExitReason(str, Enum):
    PARTIAL_TP = "PARTIAL_TP"
    STOP_LOSS = "STOP_LOSS"
    SOFT_EXIT = "SOFT_EXIT"
    TIMEOUT = "TIMEOUT"
    FORCED_CLOSE = "FORCED_CLOSE"


@dataclass(frozen=True)
class SignalEvent:
    ca: str
    source: str
    raw_text: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    message_id: str | int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Transaction:
    ca: str
    tx_hash: str
    timestamp_us: int
    sender: str
    tx_type: TxType
    amount_in: float
    amount_out: float
    price: float
    price_impact_pct: float
    is_dev_wallet: bool = False
    is_insider_wallet: bool = False


@dataclass(frozen=True)
class OrderFlowSnapshot:
    timestamp: datetime
    ca: str = ""
    total_buy_volume_sol: float = 0.0
    total_sell_volume_sol: float = 0.0
    buy_tx_count: int = 0
    sell_tx_count: int = 0
    unique_buy_wallets: int = 0
    unique_sell_wallets: int = 0
    wallet_diversity_score: float = 0.0
    whale_concentration_pct: float = 0.0
    smart_money_sells: int = 0
    dev_wallet_activity: bool = False
    insider_wallet_activity: bool = False
    avg_price_impact_pct: float = 0.0
    max_price_impact_pct: float = 0.0
    tx_velocity_per_sec: float = 0.0
    current_price: float = 0.0
    first_price: float = 0.0
    min_price: float = 0.0
    max_price: float = 0.0
    rolling_price_change_pct: float = 0.0
    price_extension_from_low_pct: float = 0.0
    price_pullback_from_high_pct: float = 0.0
    price_range_position_pct: float = 0.0
    recent_buy_volume_sol: float = 0.0
    recent_sell_volume_sol: float = 0.0
    recent_buy_tx_count: int = 0
    recent_sell_tx_count: int = 0
    recent_unique_buyers: int = 0
    recent_unique_sellers: int = 0
    recent_buy_sell_ratio: float = 0.0
    buy_pressure_score: float = 0.0
    buy_pressure_still_present: bool = False
    honeypot_score: float = 0.0
    suspicious_patterns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DexScreenerPair:
    ca: str
    pair_address: str
    liquidity_usd: float
    market_cap_usd: float
    price_usd: float
    volume_24h_usd: float
    pair_created_at: datetime
    creator_wallet: str | None
    renounced: bool
    dex_id: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class MomentumScore:
    probability: float
    confidence: str
    recommendation: str
    signals_for: list[str]
    signals_against: list[str]
    evidence_strength: float


@dataclass(frozen=True)
class ConfluenceScore:
    tier: CandidateTier
    probability: float
    reason: str


@dataclass
class Position:
    id: str
    ca: str
    entry_time: datetime
    entry_price: float
    entry_size_usd: float
    tier: str
    peak_price: float = 0.0
    peak_pnl_pct: float = 0.0
    partial_tps_executed: list[dict[str, Any]] = field(default_factory=list)
    remaining_fraction: float = 1.0
    token_amount: float = 0.0
    entry_execution: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExitSignal:
    reason: ExitReason
    fraction_to_sell: float
    exit_price: float | None = None
    note: str | None = None


@dataclass(frozen=True)
class EntryDecision:
    ca: str
    tier: CandidateTier
    probability: float
    action: str
    reason: str
    size_usd: float = 0.0
    snapshot: OrderFlowSnapshot | None = None
    momentum: MomentumScore | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "phase": self.action,
            "tokenAddress": self.ca,
            "instrument": self.ca,
            "tier": self.tier.value,
            "probability": self.probability,
            "entryAmountUsd": self.size_usd,
            "reasons": [self.reason],
            "analysis": {
                "tier": self.tier.value,
                "probability": self.probability,
                "honeypotScore": self.snapshot.honeypot_score if self.snapshot else None,
                "whaleConcentrationPct": self.snapshot.whale_concentration_pct if self.snapshot else None,
                "walletDiversity": self.snapshot.wallet_diversity_score if self.snapshot else None,
                "txVelocityPerSec": self.snapshot.tx_velocity_per_sec if self.snapshot else None,
                "uniqueBuyers": self.snapshot.unique_buy_wallets if self.snapshot else None,
                "uniqueSellers": self.snapshot.unique_sell_wallets if self.snapshot else None,
                "buyVolumeSol": self.snapshot.total_buy_volume_sol if self.snapshot else None,
                "sellVolumeSol": self.snapshot.total_sell_volume_sol if self.snapshot else None,
                "recentBuyVolumeSol": self.snapshot.recent_buy_volume_sol if self.snapshot else None,
                "recentSellVolumeSol": self.snapshot.recent_sell_volume_sol if self.snapshot else None,
                "recentBuySellRatio": self.snapshot.recent_buy_sell_ratio if self.snapshot else None,
                "recentUniqueBuyers": self.snapshot.recent_unique_buyers if self.snapshot else None,
                "recentUniqueSellers": self.snapshot.recent_unique_sellers if self.snapshot else None,
                "buyPressureScore": self.snapshot.buy_pressure_score if self.snapshot else None,
                "buyPressureStillPresent": self.snapshot.buy_pressure_still_present if self.snapshot else None,
                "avgPriceImpactPct": self.snapshot.avg_price_impact_pct if self.snapshot else None,
                "maxPriceImpactPct": self.snapshot.max_price_impact_pct if self.snapshot else None,
                "suspiciousPatterns": self.snapshot.suspicious_patterns if self.snapshot else [],
                "signalsFor": self.momentum.signals_for if self.momentum else [],
                "signalsAgainst": self.momentum.signals_against if self.momentum else [],
            },
        }
