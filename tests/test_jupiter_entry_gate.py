import pytest
from datetime import datetime, timedelta, timezone

from bot1_v3_latest.config import BotConfig, EntryConfig
from bot1_v3_latest.data_ingestion.jupiter_quote_fetcher import JupiterPaperQuote
from bot1_v3_latest.decision_engine.entry_logic import EntryDecisionEngine
from bot1_v3_latest.main import Bot1v3
from bot1_v3_latest.models import MomentumScore, OrderFlowSnapshot, Transaction, TxType


class FakeAutoGrader:
    async def record_price_observation(self, *args, **kwargs):
        return None


class FakeJupiter:
    def __init__(self, exit_usd: float):
        self.exit_usd = exit_usd

    async def quote_entry(self, ca: str, size_usd: float):
        return JupiterPaperQuote(
            side="ENTRY_USDC_TO_TOKEN",
            input_mint="USDC",
            output_mint=ca,
            input_amount=size_usd,
            output_amount=1000.0,
            effective_price_usd=size_usd / 1000.0,
            expected_output_amount=1030.0,
            slippage_bps=300,
            price_impact_pct=0.1,
            route_labels=["A"],
            source="JUPITER_ENTRY",
        )

    async def quote_exit(self, ca: str, token_amount: float):
        return JupiterPaperQuote(
            side="EXIT_TOKEN_TO_USDC",
            input_mint=ca,
            output_mint="USDC",
            input_amount=token_amount,
            output_amount=self.exit_usd,
            effective_price_usd=self.exit_usd / token_amount,
            expected_output_amount=self.exit_usd,
            slippage_bps=300,
            price_impact_pct=0.1,
            route_labels=["B"],
            source="JUPITER_EXIT",
        )


class FakeOrderFlow:
    def __init__(self, snapshot: OrderFlowSnapshot):
        self.snapshot = snapshot

    def get_snapshot(self, ca: str) -> OrderFlowSnapshot:
        return self.snapshot


class FakeScorer:
    def __init__(self, probability: float):
        self.probability = probability

    def score(self, snapshot: OrderFlowSnapshot) -> MomentumScore:
        return MomentumScore(
            probability=self.probability,
            confidence="MEDIUM",
            recommendation="WAIT",
            signals_for=["test"],
            signals_against=[],
            evidence_strength=0.5,
        )


@pytest.mark.asyncio
async def test_jupiter_entry_gate_blocks_expensive_round_trip():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(jupiter_entry_max_round_trip_loss_pct=0.04))
    bot.jupiter = FakeJupiter(exit_usd=7.52)
    bot.auto_grader = FakeAutoGrader()
    bot.latest_pair_meta = {}

    quote, gate = await bot._resolve_jupiter_entry_when_executable("CA111", 8.0)

    assert quote is None
    assert gate["blockReason"] == "JUPITER_ENTRY_ROUND_TRIP_TOO_EXPENSIVE"
    assert round(gate["roundTripLossPct"], 6) == 6.0


@pytest.mark.asyncio
async def test_jupiter_entry_gate_accepts_reasonable_round_trip():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(jupiter_entry_max_round_trip_loss_pct=0.04))
    bot.jupiter = FakeJupiter(exit_usd=7.84)
    bot.auto_grader = FakeAutoGrader()
    bot.latest_pair_meta = {}

    quote, gate = await bot._resolve_jupiter_entry_when_executable("CA111", 8.0)

    assert quote is not None
    assert gate["blockReason"] is None
    assert round(gate["roundTripLossPct"], 6) == 2.0


@pytest.mark.asyncio
async def test_jupiter_entry_gate_blocks_entry_far_above_dex_reference():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(jupiter_entry_max_round_trip_loss_pct=0.04, jupiter_entry_max_dex_premium_pct=0.25))
    bot.jupiter = FakeJupiter(exit_usd=7.84)
    bot.auto_grader = FakeAutoGrader()
    bot.latest_pair_meta = {"CA111": {"priceUsd": 0.0055}}

    quote, gate = await bot._resolve_jupiter_entry_when_executable("CA111", 8.0)

    assert quote is None
    assert gate["blockReason"] == "JUPITER_ENTRY_PRICE_PREMIUM_TOO_HIGH"
    assert gate["entryDexPremiumPct"] > 25.0


def test_stop_loss_cooldown_reason_expires_cleanly():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(stop_loss_reentry_cooldown_minutes=60))
    bot.stop_loss_cooldowns = {"CA111": datetime.now(timezone.utc).timestamp() + 120}

    assert bot._stop_loss_cooldown_reason("CA111").startswith("STOP_LOSS_REENTRY_COOLDOWN_")

    bot.stop_loss_cooldowns["CA111"] = datetime.now(timezone.utc).timestamp() - 1
    assert bot._stop_loss_cooldown_reason("CA111") is None
    assert "CA111" not in bot.stop_loss_cooldowns


def test_pending_entry_expires_before_late_jupiter_execution():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(pending_entry_max_age_seconds=20))
    now = datetime.now(timezone.utc)
    pending = {"created_at": (now - timedelta(seconds=21)).isoformat(), "tier": "TIER_S", "probability": 0.90}

    reason, analysis = bot._pending_entry_stale_block_reason("CA111", pending, now.timestamp())

    assert reason == "PENDING_ENTRY_STALE_SIGNAL"
    assert analysis["pendingAgeSec"] >= 21


def test_entry_evaluation_blocks_stale_chain_tick():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(entry_max_tick_age_seconds=8))
    now = datetime.now(timezone.utc)
    tx = Transaction(
        ca="CA111",
        tx_hash="tx-old",
        timestamp_us=int((now - timedelta(seconds=23)).timestamp() * 1_000_000),
        sender="wallet",
        tx_type=TxType.BUY,
        amount_in=1.0,
        amount_out=100.0,
        price=0.001,
        price_impact_pct=0.0,
    )

    reason, analysis = bot._entry_tick_age_block_reason("CA111", tx, now.timestamp())

    assert reason == "ENTRY_BLOCK_STALE_TICK"
    assert analysis["tickAgeSec"] >= 23


def test_pending_entry_cancels_when_decision_tick_is_stale():
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(pending_entry_max_tick_age_seconds=8))
    now = datetime.now(timezone.utc)
    pending = {
        "created_at": now.isoformat(),
        "tier": "TIER_S",
        "probability": 0.98,
        "reason": "BAYESIAN_TIER_S_ENTRY",
        "entry_tick_price": 0.001,
        "entry_tick_timestamp_us": int((now - timedelta(seconds=23)).timestamp() * 1_000_000),
    }

    reason, analysis = bot._pending_entry_tick_stale_block_reason("CA111", pending, now.timestamp())

    assert reason == "PENDING_ENTRY_STALE_TICK"
    assert analysis["tickAgeSec"] >= 23


def test_pending_tier_s_entry_is_revalidated_before_execution():
    snapshot = OrderFlowSnapshot(
        timestamp=datetime.now(timezone.utc),
        ca="CA111",
        total_buy_volume_sol=1.0,
        total_sell_volume_sol=0.1,
        buy_tx_count=6,
        sell_tx_count=1,
        unique_buy_wallets=5,
        unique_sell_wallets=1,
        wallet_diversity_score=0.8,
        whale_concentration_pct=20.0,
        tx_velocity_per_sec=2.0,
        current_price=0.001,
        recent_buy_volume_sol=0.7,
        recent_sell_volume_sol=0.05,
        recent_buy_tx_count=4,
        recent_sell_tx_count=1,
        recent_unique_buyers=4,
        recent_unique_sellers=1,
        recent_buy_sell_ratio=14.0,
        buy_pressure_score=0.8,
        buy_pressure_still_present=True,
    )
    bot = object.__new__(Bot1v3)
    bot.config = BotConfig(entry=EntryConfig(pending_entry_revalidate_enabled=True, pending_entry_min_probability=0.70))
    bot.order_flow = FakeOrderFlow(snapshot)
    bot.scorer = FakeScorer(0.78)
    bot.entry_engine = EntryDecisionEngine(bot.config.entry)
    pending = {"tier": "TIER_S", "probability": 0.90}

    reason, analysis = bot._pending_entry_revalidation_block_reason("CA111", pending)

    assert reason == "PENDING_ENTRY_TIER_S_DEGRADED"
    assert analysis["currentTier"] == "TIER_A"
