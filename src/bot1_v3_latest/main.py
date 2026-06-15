from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import logging
import signal

import aiosqlite

from bot1_v3_latest.config import BotConfig, EntryConfig, load_config
from bot1_v3_latest.dashboard import Dashboard
from bot1_v3_latest.database.ledger import Ledger
from bot1_v3_latest.database.metrics import MetricsCalculator
from bot1_v3_latest.database.schema import init_db
from bot1_v3_latest.database.shared_equity import SharedPaperEquityLedger
from bot1_v3_latest.data_ingestion.dexscreener_fetcher import DexScreenerFetcher
from bot1_v3_latest.data_ingestion.jupiter_quote_fetcher import JupiterPaperQuote, JupiterQuoteFetcher
from bot1_v3_latest.data_ingestion.telegram_broadcaster import TelegramBroadcasterAdapter
from bot1_v3_latest.data_ingestion.telegram_listener import TelegramCallScraperAdapter
from bot1_v3_latest.data_ingestion.websocket_manager import HeliusWebSocketManager
from bot1_v3_latest.decision_engine.entry_logic import EntryDecisionEngine
from bot1_v3_latest.decision_engine.position_monitor import PositionMonitor
from bot1_v3_latest.event_processing.order_flow_analyzer import OrderFlowAnalyzer
from bot1_v3_latest.execution.paper_trader import PaperTrader
from bot1_v3_latest.models import CandidateTier, ExitReason, OrderFlowSnapshot, SignalEvent, Transaction
from bot1_v3_latest.risk.adaptive_entry import AdaptiveEntryRiskManager, AdaptiveEntryState
from bot1_v3_latest.scoring.auto_grader import Bot1AutoGrader
from bot1_v3_latest.scoring.bayesian_momentum_scorer import BayesianMomentumScorer

logger = logging.getLogger(__name__)


class Bot1v3:
    """Main orchestrator for the Telegram-only tick-level paper bot."""

    def __init__(self, config: BotConfig) -> None:
        self.config = config
        init_db(config.storage.sqlite_path)
        self.ledger = Ledger(config.storage.sqlite_path)
        self.shared_equity = SharedPaperEquityLedger(config.storage.shared_equity_path)
        self.metrics = MetricsCalculator(config.storage.sqlite_path)
        self.broadcaster = TelegramBroadcasterAdapter(config.telegram)
        self.listener = TelegramCallScraperAdapter(config.telegram)
        self.listener.set_command_handler(self.on_telegram_command)
        self.websocket = HeliusWebSocketManager(config.helius)
        self.dex = DexScreenerFetcher(config.goplus)
        self.jupiter = JupiterQuoteFetcher(config.jupiter, config.helius)
        self.order_flow = OrderFlowAnalyzer(config.order_flow.monitoring_window_seconds)
        self.scorer = BayesianMomentumScorer()
        self.base_entry_config = config.entry
        self.adaptive_entry = AdaptiveEntryRiskManager(config.entry, config.adaptive_entry)
        self.adaptive_entry_state = AdaptiveEntryState("SAFE", 0, 0.0, 0.0, 0.0, 0, 0)
        self.entry_engine = EntryDecisionEngine(config.entry)
        self.paper = PaperTrader(self.ledger)
        self.position_monitor = PositionMonitor(config.exit)
        self.auto_grader = Bot1AutoGrader(config.auto_grading, config.storage.sqlite_path, self.dex, self.broadcaster)
        self.latest_prices: dict[str, float] = {}
        self.latest_pair_meta: dict[str, dict[str, float]] = {}
        self.pending_execution_entries: dict[str, dict] = {}
        self.pending_exit_quote_failures: dict[str, dict] = {}
        self.stop_loss_cooldowns: dict[str, float] = {}
        self.entry_pause_until_ts = 0.0
        self.entry_pause_reason = ""
        self.entry_pause_loss_streak = 0
        self.exits_in_progress: set[str] = set()
        self.last_health: dict[str, bool] = {"telegram": False, "helius": False}
        self.consecutive_profitable_exits = 0
        self.running = False

    async def start(self) -> None:
        self.running = True
        logger.info("BOT1 v3.1 startup: Telegram-only tick engine initialized. Discord disabled.")
        await self.reconcile_stale_accepts_on_start()
        await self.restore_open_positions_on_start()
        await self.restore_stop_loss_cooldowns_on_start()
        await self.refresh_dynamic_exit_state()
        await self.refresh_adaptive_entry_state()
        tasks = [
            asyncio.create_task(self.websocket.start(), name="helius-websocket"),
            asyncio.create_task(self.listener.start(self.on_early_signal), name="telegram-listener"),
            asyncio.create_task(Dashboard(self.metrics, self).print_realtime_dashboard(), name="dashboard"),
            asyncio.create_task(self.health_alert_loop(), name="health-alerts"),
            asyncio.create_task(self.candidate_timeout_loop(), name="candidate-timeouts"),
            asyncio.create_task(self.adaptive_entry_loop(), name="adaptive-entry-risk"),
            asyncio.create_task(self.paper_position_price_loop(), name="paper-position-price-monitor"),
            asyncio.create_task(self.auto_grader.observation_loop(), name="auto-grader-observations"),
            asyncio.create_task(self.auto_grader.grade_loop(), name="auto-grader"),
        ]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            await self.shutdown()

    async def on_early_signal(self, signal_event: SignalEvent) -> None:
        logger.info("New CA detected from %s: %s", signal_event.source, signal_event.ca)
        cooldown_reason = self._stop_loss_cooldown_reason(signal_event.ca)
        if cooldown_reason is not None:
            await self._send_stop_loss_cooldown_decline(signal_event.ca, cooldown_reason)
            return
        pair = await self.dex.fetch_pair(signal_event.ca)
        if pair is None:
            payload = {"ca": signal_event.ca, "tokenAddress": signal_event.ca, "phase": "DECLINE", "tier": "DECLINE", "probability": 0.001, "reasons": ["DEXSCREENER_PAIR_NOT_FOUND"]}
            decision_id = await self.ledger.record_decision({**payload, "decision": "DECLINE", "reason": "DEXSCREENER_PAIR_NOT_FOUND"})
            await self._send_decision_and_record(decision_id, payload)
            return
        if pair and pair.liquidity_usd < self.config.entry.min_liquidity_usd:
            payload = {"ca": signal_event.ca, "tokenAddress": signal_event.ca, "phase": "DECLINE", "tier": "DECLINE", "probability": 0.001, "reasons": ["LIQUIDITY_BELOW_MINIMUM"]}
            decision_id = await self.ledger.record_decision({**payload, "decision": "DECLINE", "reason": "LIQUIDITY_BELOW_MINIMUM", "dex_liquidity": pair.liquidity_usd, "dex_market_cap": pair.market_cap_usd})
            await self.auto_grader.record_price_observation(signal_event.ca, pair.price_usd, pair.liquidity_usd, pair.market_cap_usd, "DEXSCREENER_DECISION_BASELINE")
            await self._send_decision_and_record(decision_id, payload)
            return
        self.latest_pair_meta[signal_event.ca] = {"liquidityUsd": pair.liquidity_usd, "marketCapUsd": pair.market_cap_usd, "priceUsd": pair.price_usd}
        goplus_score = await self.dex.check_honeypot_goplus(signal_event.ca)
        if goplus_score > self.config.entry.max_honeypot_score:
            payload = {"ca": signal_event.ca, "tokenAddress": signal_event.ca, "phase": "DECLINE", "tier": "DECLINE", "probability": 0.001, "reasons": ["GOPLUS_HONEYPOT_CONFIRMED"]}
            decision_id = await self.ledger.record_decision({**payload, "decision": "DECLINE", "reason": "GOPLUS_HONEYPOT_CONFIRMED"})
            await self.auto_grader.record_price_observation(signal_event.ca, pair.price_usd, pair.liquidity_usd, pair.market_cap_usd, "DEXSCREENER_DECISION_BASELINE")
            await self._send_decision_and_record(decision_id, payload)
            return
        self.entry_engine.register_signal(signal_event.ca)
        self.websocket.track_ca(signal_event.ca, self.on_transaction, mention_addresses=[pair.pair_address])
        logger.info("Candidate accepted for monitoring: %s", signal_event.ca)
        payload = {
            "ca": signal_event.ca,
            "tokenAddress": signal_event.ca,
            "phase": "ACCEPT",
            "tier": "WATCH",
            "probability": 0.0,
            "source": "BOT1_V3_TELEGRAM_INTAKE",
            "sourceLabel": "Bot1 v3.1 Telegram Tick Intake",
            "reasons": ["ACCEPTED_FOR_TICK_MONITORING"],
            "liquidityUsd": pair.liquidity_usd,
            "marketCapUsd": pair.market_cap_usd,
            "analysisText": (
                "CA passed DexScreener liquidity/honeypot gates and is now subscribed on Helius. "
                "No entry yet; waiting for tick-level order-flow confirmation."
            ),
        }
        decision_id = await self.ledger.record_decision({**payload, "decision": "ACCEPT_MONITOR", "reason": "ACCEPTED_FOR_TICK_MONITORING", "dex_liquidity": pair.liquidity_usd, "dex_market_cap": pair.market_cap_usd})
        await self._send_decision_and_record(decision_id, payload)

    async def on_transaction(self, ca: str, tx: Transaction) -> None:
        await self.ledger.record_transaction(tx)
        snapshot = self.order_flow.add_transaction(tx)
        if self._has_open_position(ca):
            updated_from_tick = await self._update_positions_for_ca_from_tick(ca, tx)
            if not updated_from_tick:
                await self._update_positions_for_ca(ca, self.latest_pair_meta.get(ca, {}).get("priceUsd", 0.0), "DEXSCREENER_CACHED")
            return
        cooldown_reason = self._stop_loss_cooldown_reason(ca)
        if cooldown_reason is not None:
            await self._send_stop_loss_cooldown_decline(ca, cooldown_reason)
            self._cleanup_candidate(ca)
            return
        if ca in self.pending_execution_entries:
            await self._try_pending_execution_entry(ca)
            return
        tick_age_reason, tick_age_analysis = self._entry_tick_age_block_reason(ca, tx)
        if tick_age_reason:
            logger.info("Skipped entry evaluation for stale tick: %s reason=%s analysis=%s", ca, tick_age_reason, tick_age_analysis)
            return
        momentum = self.scorer.score(snapshot)
        decision = self.entry_engine.evaluate(ca, snapshot, momentum)
        entry_pause_reason = self._entry_pause_reason()
        if decision.action == "ENTRY" and entry_pause_reason:
            await self._decline_entry_due_to_pause(ca, decision, entry_pause_reason)
            return
        decision_id = await self.ledger.record_decision({
            "ca": ca,
            "tier": decision.tier.value,
            "probability": decision.probability,
            "decision": decision.action,
            "reason": decision.reason,
            "dex_liquidity": self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
            "dex_market_cap": self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
            "snapshot": snapshot.__dict__,
        })
        if decision.action == "ENTRY":
            logger.info(
                "Candidate entry decision %s tier=%s probability=%.3f reason=%s",
                ca,
                decision.tier.value,
                decision.probability,
                decision.reason,
            )
            baseline_price = self.latest_pair_meta.get(ca, {}).get("priceUsd", 0)
            await self.auto_grader.record_price_observation(
                ca,
                baseline_price,
                self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
                self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
                "DEXSCREENER_DECISION_BASELINE",
            )
            if self.config.confirmation_test_mode.enabled:
                display_entry_price = baseline_price if baseline_price and baseline_price > 0 else None
                test_mode_payload = {
                    "enabled": True,
                    "mode": self.config.confirmation_test_mode.mode,
                    "reason": self.config.confirmation_test_mode.reason,
                    "confirmationOnly": True,
                    "paperOrderSuppressed": self.config.confirmation_test_mode.paper_order_suppressed,
                    "wouldEntryAmountUsd": decision.size_usd,
                    "decisionTickPrice": tx.price,
                    "priceSource": "DEXSCREENER_DECISION_BASELINE",
                }
                if display_entry_price is not None:
                    test_mode_payload["wouldEntryPriceUsd"] = display_entry_price
                payload = {
                    **decision.to_payload(),
                    "phase": "ENTRY",
                    "source": "BOT1_V3_TICK_ENGINE",
                    "sourceLabel": "Bot1 v3.1 Tick Bayesian Confirmation",
                    "entryAmountUsd": None,
                    "entryPriceUsd": None,
                    "testMode": test_mode_payload,
                    "paperOrderSuppressed": self.config.confirmation_test_mode.paper_order_suppressed,
                    "analysisText": (
                        "Evidence-first passed. Confirmation test mode suppressed the paper order; "
                        f"planned notional ${decision.size_usd:.2f}; Bayesian probability {decision.probability:.3f}. "
                        "Mark Benar/Salah manually to score this would-entry."
                    ),
                }
                await self._send_decision_and_record(decision_id, payload)
                self.websocket.untrack_ca(ca)
                self.entry_engine.forget(ca)
                self.order_flow.clear_buffer(ca)
                return
            self.pending_execution_entries[ca] = {
                "decision_id": decision_id,
                "tier": decision.tier.value,
                "probability": decision.probability,
                "reason": decision.reason,
                "size_usd": decision.size_usd,
                "entry_tick_price": snapshot.current_price or tx.price,
                "entry_tick_timestamp_us": tx.timestamp_us,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "last_quote_check_ts": 0.0,
                "last_block_reason": None,
            }
            await self._try_pending_execution_entry(ca)
        elif decision.action == "DECLINE":
            baseline_price = self.latest_pair_meta.get(ca, {}).get("priceUsd", 0)
            await self.auto_grader.record_price_observation(
                ca,
                baseline_price,
                self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
                self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
                "DEXSCREENER_DECISION_BASELINE",
            )
            payload = decision.to_payload()
            if snapshot.suspicious_patterns:
                payload["reasons"] = [decision.reason, *snapshot.suspicious_patterns]
            await self._send_decision_and_record(decision_id, payload)
            tx_count = snapshot.buy_tx_count + snapshot.sell_tx_count
            if self._decline_allows_rescue(decision.reason, tx_count):
                logger.info("Candidate soft-declined but kept in rescue lane: %s reason=%s tx_count=%s", ca, decision.reason, tx_count)
            else:
                self._cleanup_candidate(ca)
        elif decision.action == "WATCH":
            logger.info("Candidate watch update %s tier=%s probability=%.3f reason=%s", ca, decision.tier.value, decision.probability, decision.reason)
        await self._update_positions_for_ca(ca, self.latest_pair_meta.get(ca, {}).get("priceUsd", 0.0), "DEXSCREENER_CACHED")

    async def _send_decision_and_record(self, decision_id: str, payload: dict) -> None:
        sender = getattr(self.broadcaster, "send_decision_with_result", None)
        if sender is None:
            await self.broadcaster.send_decision(payload)
            send_result = None
        else:
            send_result = await sender(payload)
        await self.ledger.record_telegram_message(decision_id, payload, send_result)

    async def _send_trade_update_and_record(self, decision_id: str, payload: dict) -> None:
        sender = getattr(self.broadcaster, "send_trade_update_with_result", None)
        if sender is None:
            await self.broadcaster.send_trade_update(payload)
            send_result = None
        else:
            send_result = await sender(payload)
        await self.ledger.record_telegram_message(decision_id, payload, send_result)

    async def _update_positions_for_ca(self, ca: str, price: float, source: str) -> None:
        if price <= 0:
            return
        snapshot = self.order_flow.get_snapshot(ca)
        sell_pressure_exit = self._sell_pressure_exit(snapshot)
        for position_id, position in list(self.paper.positions.items()):
            if position.ca != ca:
                continue
            if position_id in self.exits_in_progress:
                continue
            if position_id not in self.position_monitor.positions:
                self.position_monitor.add_position(position)
            position_price = self._sanitize_position_monitor_price(position, price, source)
            if position_price is None:
                continue
            if hasattr(self, "latest_prices"):
                self.latest_prices[ca] = position_price
            momentum = self.scorer.score(self.order_flow.get_snapshot(ca))
            effective_profit_grab_min = self._effective_profit_grab_min_pnl_pct()
            exit_signal = self.position_monitor.on_price_update(
                position_id,
                position_price,
                momentum,
                sell_pressure_exit=sell_pressure_exit,
                profit_grab_min_pnl_pct=effective_profit_grab_min,
            )
            if not exit_signal:
                self.pending_exit_quote_failures.pop(position_id, None)
                continue
            self.exits_in_progress.add(position_id)
            try:
                live_position = self.paper.positions.get(position_id)
                if live_position is None:
                    self._rollback_unsettled_partial_tp(position, exit_signal.note)
                    continue
                exit_quote = await self._resolve_jupiter_paper_exit(live_position, exit_signal.fraction_to_sell)
                if exit_quote is None:
                    self._rollback_unsettled_partial_tp(live_position, exit_signal.note)
                    self._record_deferred_exit_quote(position_id, ca, exit_signal, position_price, source)
                    continue
                self.pending_exit_quote_failures.pop(position_id, None)
                if position_id not in self.paper.positions:
                    self._rollback_unsettled_partial_tp(live_position, exit_signal.note)
                    continue
                net_exit_pnl_pct = self._net_exit_pnl_pct(live_position, exit_signal.fraction_to_sell, exit_quote.output_amount)
                if self._should_skip_unconfirmed_stop_loss_after_jupiter_quote(exit_signal.reason, net_exit_pnl_pct):
                    logger.info(
                        "Skipped STOP_LOSS for %s because executable Jupiter net PnL %.2f%% is above stop threshold %.2f%%; "
                        "treating trigger as noise",
                        ca,
                        net_exit_pnl_pct * 100.0,
                        self.config.exit.stop_loss_pct * 100.0,
                    )
                    continue
                if self._should_skip_early_stop_loss_after_jupiter_quote(live_position, exit_signal.reason, net_exit_pnl_pct):
                    logger.info(
                        "Skipped early STOP_LOSS for %s because position age is below %.1fs and executable Jupiter net PnL %.2f%% "
                        "has not breached severe threshold %.2f%%",
                        ca,
                        self.config.exit.stop_loss_min_hold_seconds,
                        net_exit_pnl_pct * 100.0,
                        self.config.exit.stop_loss_severe_pct * 100.0,
                    )
                    continue
                if self._should_skip_profit_exit_after_jupiter_quote(exit_signal.reason, net_exit_pnl_pct):
                    self._rollback_unsettled_partial_tp(live_position, exit_signal.note)
                    logger.info(
                        "Skipped %s for %s because Jupiter net PnL %.2f%% is below guard %.2f%% after slippage",
                        exit_signal.reason.value,
                        ca,
                        net_exit_pnl_pct * 100.0,
                        self.config.exit.jupiter_profit_exit_min_net_pnl_pct * 100.0,
                    )
                    continue
                result = await self.paper.execute_exit(
                    position_id,
                    position_price,
                    exit_signal.reason,
                    exit_signal.fraction_to_sell,
                    received_usd=exit_quote.output_amount,
                    execution=exit_quote.to_payload(),
                )
                result["phase"] = exit_signal.reason.value if exit_signal.reason != ExitReason.PARTIAL_TP else "PARTIAL_TP"
                result["priceSource"] = exit_quote.source
                result["triggerPriceSource"] = source
                result["triggerPriceUsd"] = position_price
                result["jupiterNetPnlPctBeforeExit"] = net_exit_pnl_pct * 100.0
                result["exitNote"] = exit_signal.note
                result["profitGrabMinPnlPct"] = effective_profit_grab_min * 100.0
                result["consecutiveProfitableExitsBefore"] = self.consecutive_profitable_exits
                result["sharedEquityUsd"] = self.shared_equity.record_realized_pnl(
                    "bot1",
                    position_id,
                    ca,
                    str(result["phase"]),
                    float(result.get("pnlUsd") or 0.0),
                    float(result.get("pnlPct") or 0.0),
                    result,
                )
                if position_id not in self.paper.positions:
                    self._record_closed_exit_for_dynamic_state(float(result.get("pnlPct") or 0.0))
                    result["consecutiveProfitableExitsAfter"] = self.consecutive_profitable_exits
                    self.position_monitor.remove(position_id)
                    self.pending_exit_quote_failures.pop(position_id, None)
                    if exit_signal.reason == ExitReason.STOP_LOSS:
                        self._set_stop_loss_cooldown(ca)
                    if not self._has_open_position(ca):
                        self.websocket.untrack_ca(ca)
                        self.entry_engine.forget(ca)
                        self.order_flow.clear_buffer(ca)
                await self._send_trade_update_and_record(position_id, result)
            finally:
                self.exits_in_progress.discard(position_id)

    def _sanitize_position_monitor_price(self, position, price: float, source: str) -> float | None:
        if price <= 0:
            return None
        source_upper = str(source or "").upper()
        if "DEXSCREENER" in source_upper and position.entry_price > 0:
            ratio = float(price) / float(position.entry_price)
            min_ratio = float(self.config.exit.direct_price_min_entry_ratio)
            max_ratio = float(self.config.exit.direct_price_max_entry_ratio)
            if ratio < min_ratio or ratio > max_ratio:
                logger.warning(
                    "Ignored %s position price for %s because price/entry ratio %.2f is outside %.2f..%.2f "
                    "price=%s entry=%s",
                    source,
                    position.ca,
                    ratio,
                    min_ratio,
                    max_ratio,
                    price,
                    position.entry_price,
                )
                return None
        return price

    async def _update_positions_for_ca_from_tick(self, ca: str, tx: Transaction) -> bool:
        if not self.config.exit.tick_exit_monitor_enabled or tx.price <= 0:
            return False
        if float(tx.amount_in or 0.0) < float(self.config.exit.tick_exit_min_sol_amount):
            return False
        updated = False
        for position in list(self.paper.positions.values()):
            if position.ca != ca:
                continue
            tick_price = self._position_usd_price_from_relative_tick(position, tx.price)
            if tick_price is None:
                continue
            updated = True
            await self._update_positions_for_ca(ca, tick_price, "HELIUS_TICK_RELATIVE")
        return updated

    def _position_usd_price_from_relative_tick(self, position, current_tick_price: float) -> float | None:
        execution = position.entry_execution if isinstance(position.entry_execution, dict) else {}
        entry_tick_price = execution.get("entryTickPrice") or execution.get("decisionTickPrice")
        if not isinstance(entry_tick_price, (int, float)) or entry_tick_price <= 0:
            return None
        relative_move = float(current_tick_price) / float(entry_tick_price)
        if relative_move <= 0 or relative_move < 0.05 or relative_move > 20.0:
            return None
        return float(position.entry_price) * relative_move

    async def paper_position_price_loop(self) -> None:
        while self.running:
            await asyncio.sleep(max(1.0, float(self.config.exit.paper_price_poll_interval_sec)))
            open_cas = sorted({position.ca for position in self.paper.positions.values()})
            for ca in open_cas:
                try:
                    pair = await self.dex.fetch_pair(ca)
                except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
                    logger.warning("Paper position DexScreener price fetch failed for %s: %s", ca, exc)
                    continue
                if pair is None or pair.price_usd <= 0:
                    continue
                self.latest_pair_meta[ca] = {
                    "liquidityUsd": pair.liquidity_usd,
                    "marketCapUsd": pair.market_cap_usd,
                    "priceUsd": pair.price_usd,
                }
                self.latest_prices[ca] = pair.price_usd
                await self.auto_grader.record_price_observation(ca, pair.price_usd, pair.liquidity_usd, pair.market_cap_usd, "DEXSCREENER_PAPER_MONITOR")
                await self._update_positions_for_ca(ca, pair.price_usd, "DEXSCREENER_PAPER_MONITOR")

    async def _resolve_paper_usd_price(self, ca: str) -> float | None:
        try:
            pair = await self.dex.fetch_pair(ca)
        except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
            logger.warning("DexScreener entry price refresh failed for %s: %s", ca, exc)
            pair = None
        if pair is not None and pair.price_usd > 0:
            self.latest_pair_meta[ca] = {
                "liquidityUsd": pair.liquidity_usd,
                "marketCapUsd": pair.market_cap_usd,
                "priceUsd": pair.price_usd,
            }
            await self.auto_grader.record_price_observation(ca, pair.price_usd, pair.liquidity_usd, pair.market_cap_usd, "DEXSCREENER_PAPER_ENTRY")
            return pair.price_usd
        fallback = self.latest_pair_meta.get(ca, {}).get("priceUsd", 0.0)
        return float(fallback) if fallback and fallback > 0 else None

    async def _try_pending_execution_entry(self, ca: str) -> None:
        pending = self.pending_execution_entries.get(ca)
        if pending is None or self._has_open_position(ca):
            return
        now_ts = datetime.now(timezone.utc).timestamp()
        pause_reason = self._entry_pause_reason(now_ts)
        if pause_reason:
            await self._cancel_pending_execution_entry(ca, pause_reason, self._entry_pause_analysis(ca, pending))
            return
        stale_reason, stale_analysis = self._pending_entry_stale_block_reason(ca, pending, now_ts)
        if stale_reason:
            await self._cancel_pending_execution_entry(ca, stale_reason, stale_analysis)
            return
        tick_age_reason, tick_age_analysis = self._pending_entry_tick_stale_block_reason(ca, pending, now_ts)
        if tick_age_reason:
            await self._cancel_pending_execution_entry(ca, tick_age_reason, tick_age_analysis)
            return
        revalidation_reason, revalidation_analysis = self._pending_entry_revalidation_block_reason(ca, pending)
        if revalidation_reason:
            await self._cancel_pending_execution_entry(ca, revalidation_reason, revalidation_analysis)
            return
        last_check = float(pending.get("last_quote_check_ts") or 0.0)
        interval = max(0.1, float(self.config.entry.jupiter_entry_quote_check_interval_sec))
        if now_ts - last_check < interval:
            return
        pending["last_quote_check_ts"] = now_ts
        entry_quote, gate = await self._resolve_jupiter_entry_when_executable(ca, float(pending["size_usd"]))
        if entry_quote is None:
            block_reason = gate.get("blockReason") or "JUPITER_ENTRY_QUOTE_NOT_EXECUTABLE"
            if pending.get("last_block_reason") != block_reason:
                pending["last_block_reason"] = block_reason
                logger.info("Pending entry waiting for executable Jupiter quote: %s reason=%s gate=%s", ca, block_reason, gate)
            return
        await self._execute_jupiter_paper_entry(ca, pending, entry_quote, gate)

    def _pending_entry_stale_block_reason(self, ca: str, pending: dict, now_ts: float | None = None) -> tuple[str | None, dict]:
        max_age = int(self.config.entry.pending_entry_max_age_seconds)
        if max_age <= 0:
            return None, {}
        now_ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
        created_ts = self._pending_entry_created_ts(pending, now_ts)
        age_sec = max(0.0, now_ts - created_ts)
        if age_sec <= max_age:
            return None, {}
        return (
            "PENDING_ENTRY_STALE_SIGNAL",
            {
                "ca": ca,
                "pendingAgeSec": age_sec,
                "maxPendingAgeSec": max_age,
                "originalTier": pending.get("tier"),
                "originalProbability": pending.get("probability"),
                "originalReason": pending.get("reason"),
                "entryTickPrice": pending.get("entry_tick_price"),
                "message": "Entry decision expired before Jupiter became safely executable; paper entry was canceled to avoid stale peak entries.",
            },
        )

    @staticmethod
    def _pending_entry_created_ts(pending: dict, fallback_ts: float) -> float:
        created_at = pending.get("created_at")
        if isinstance(created_at, (int, float)):
            return float(created_at)
        if isinstance(created_at, str) and created_at:
            try:
                return datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return fallback_ts
        return fallback_ts

    def _entry_tick_age_block_reason(self, ca: str, tx: Transaction, now_ts: float | None = None) -> tuple[str | None, dict]:
        max_age = float(self.config.entry.entry_max_tick_age_seconds)
        if max_age <= 0:
            return None, {}
        now_ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
        tick_ts = float(tx.timestamp_us or 0) / 1_000_000.0
        if tick_ts <= 0:
            return None, {}
        age_sec = now_ts - tick_ts
        if age_sec <= max_age:
            return None, {}
        return (
            "ENTRY_BLOCK_STALE_TICK",
            {
                "ca": ca,
                "tickAgeSec": age_sec,
                "maxTickAgeSec": max_age,
                "txHash": tx.tx_hash,
                "txType": tx.tx_type.value if hasattr(tx.tx_type, "value") else str(tx.tx_type),
                "tickTimestampUs": tx.timestamp_us,
                "message": "Entry evaluation ignored this tick because the WebSocket delivered it too late for reliable entry timing.",
            },
        )

    def _pending_entry_tick_stale_block_reason(self, ca: str, pending: dict, now_ts: float | None = None) -> tuple[str | None, dict]:
        max_age = float(self.config.entry.pending_entry_max_tick_age_seconds)
        if max_age <= 0:
            return None, {}
        raw_tick_ts = pending.get("entry_tick_timestamp_us")
        if not isinstance(raw_tick_ts, (int, float)) or raw_tick_ts <= 0:
            return None, {}
        now_ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
        tick_ts = float(raw_tick_ts) / 1_000_000.0
        age_sec = now_ts - tick_ts
        if age_sec <= max_age:
            return None, {}
        return (
            "PENDING_ENTRY_STALE_TICK",
            {
                "ca": ca,
                "tickAgeSec": age_sec,
                "maxTickAgeSec": max_age,
                "originalTier": pending.get("tier"),
                "originalProbability": pending.get("probability"),
                "originalReason": pending.get("reason"),
                "entryTickPrice": pending.get("entry_tick_price"),
                "entryTickTimestampUs": raw_tick_ts,
                "message": "Entry decision used an old chain tick; paper entry was canceled to avoid buying after delayed pump data.",
            },
        )

    def _pending_entry_revalidation_block_reason(self, ca: str, pending: dict) -> tuple[str | None, dict]:
        if not self.config.entry.pending_entry_revalidate_enabled:
            return None, {}
        snapshot = self.order_flow.get_snapshot(ca)
        momentum = self.scorer.score(snapshot)
        confluence = self.entry_engine.confluence.score(momentum, snapshot)
        original_probability = float(pending.get("probability") or 0.0)
        min_probability = max(
            float(self.config.entry.pending_entry_min_probability),
            original_probability - float(self.config.entry.pending_entry_max_probability_drop),
        )
        tick_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        recent_tick_count = snapshot.recent_buy_tx_count + snapshot.recent_sell_tx_count
        analysis = {
            "ca": ca,
            "originalTier": pending.get("tier"),
            "originalProbability": original_probability,
            "currentTier": confluence.tier.value,
            "currentProbability": momentum.probability,
            "minRequiredProbability": min_probability,
            "currentReason": confluence.reason,
            "tickCount": tick_count,
            "buyTxCount": snapshot.buy_tx_count,
            "sellTxCount": snapshot.sell_tx_count,
            "uniqueBuyers": snapshot.unique_buy_wallets,
            "uniqueSellers": snapshot.unique_sell_wallets,
            "recentTickCount": recent_tick_count,
            "recentBuySellRatio": snapshot.recent_buy_sell_ratio,
            "recentUniqueBuyers": snapshot.recent_unique_buyers,
            "buyPressureScore": snapshot.buy_pressure_score,
            "buyPressureStillPresent": snapshot.buy_pressure_still_present,
            "whaleConcentrationPct": snapshot.whale_concentration_pct,
            "honeypotScore": snapshot.honeypot_score,
            "maxPriceImpactPct": snapshot.max_price_impact_pct,
            "pricePullbackFromHighPct": snapshot.price_pullback_from_high_pct,
            "suspiciousPatterns": snapshot.suspicious_patterns,
            "message": "Entry was rechecked against the latest tick-level order-flow before paper execution.",
        }
        if confluence.tier == CandidateTier.DECLINE:
            return "PENDING_ENTRY_REVALIDATION_DECLINED", analysis
        original_tier = str(pending.get("tier") or "")
        if original_tier == CandidateTier.TIER_S.value and confluence.tier != CandidateTier.TIER_S:
            return "PENDING_ENTRY_TIER_S_DEGRADED", analysis
        if original_tier == CandidateTier.TIER_A.value and confluence.tier not in {CandidateTier.TIER_S, CandidateTier.TIER_A}:
            return "PENDING_ENTRY_TIER_A_DEGRADED", analysis
        if momentum.probability < min_probability:
            return "PENDING_ENTRY_PROBABILITY_DROPPED", analysis
        if snapshot.honeypot_score > float(self.config.entry.pending_entry_max_honeypot_score):
            return "PENDING_ENTRY_HONEYPOT_RISK_INCREASED", analysis
        if snapshot.whale_concentration_pct > float(self.config.entry.pending_entry_max_whale_concentration_pct):
            return "PENDING_ENTRY_WHALE_CONCENTRATION_TOO_HIGH", analysis
        if snapshot.max_price_impact_pct > float(self.config.entry.pending_entry_max_price_impact_pct):
            return "PENDING_ENTRY_PRICE_IMPACT_TOO_HIGH", analysis
        if tick_count >= self.config.entry.entry_quality_min_ticks:
            total_ratio = snapshot.total_buy_volume_sol / max(snapshot.total_sell_volume_sol, 0.001)
            analysis["totalBuySellRatio"] = total_ratio
            if total_ratio < self.config.entry.entry_min_buy_sell_ratio and not self._pending_recent_buy_pressure_ok(snapshot):
                return "PENDING_ENTRY_SELL_PRESSURE_INCREASED", analysis
        if recent_tick_count >= 3 and not self._pending_recent_buy_pressure_ok(snapshot):
            return "PENDING_ENTRY_RECENT_BUY_PRESSURE_WEAK", analysis
        if (
            snapshot.price_pullback_from_high_pct > float(self.config.entry.pending_entry_max_pullback_from_high_pct)
            and not self._pending_recent_buy_pressure_ok(snapshot)
        ):
            return "PENDING_ENTRY_PULLBACK_TOO_DEEP", analysis
        return None, analysis

    def _pending_recent_buy_pressure_ok(self, snapshot: OrderFlowSnapshot) -> bool:
        if not bool(snapshot.buy_pressure_still_present):
            return False
        if snapshot.buy_pressure_score < float(self.config.entry.pending_entry_min_buy_pressure_score):
            return False
        if snapshot.recent_buy_sell_ratio < float(self.config.entry.pending_entry_min_recent_buy_sell_ratio):
            return False
        if snapshot.recent_unique_buyers < int(self.config.entry.pending_entry_min_recent_unique_buyers):
            return False
        return True

    async def _cancel_pending_execution_entry(self, ca: str, reason: str, analysis: dict) -> None:
        pending = self.pending_execution_entries.pop(ca, None)
        if pending is None:
            return
        logger.info("Pending entry canceled: %s reason=%s analysis=%s", ca, reason, analysis)
        payload = {
            "ca": ca,
            "tokenAddress": ca,
            "phase": "DECLINE",
            "tier": "DECLINE",
            "probability": float(analysis.get("currentProbability") or analysis.get("originalProbability") or pending.get("probability") or 0.0),
            "source": "BOT1_V3_PENDING_ENTRY_GUARD",
            "sourceLabel": "Bot1 v3.1 Pending Entry Guard",
            "reasons": [reason],
            "analysis": analysis,
            "analysisText": (
                "Paper entry was canceled after tick-level revalidation. "
                "The bot now requires the chart/order-flow to still be valid when Jupiter becomes executable."
            ),
        }
        decision_id = await self.ledger.record_decision({
            **payload,
            "decision": "DECLINE",
            "reason": reason,
            "dex_liquidity": self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
            "dex_market_cap": self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
        })
        await self._send_decision_and_record(decision_id, payload)
        snapshot = self.order_flow.get_snapshot(ca)
        tx_count = snapshot.buy_tx_count + snapshot.sell_tx_count
        if self._decline_allows_rescue(reason, tx_count):
            self._keep_candidate_in_rescue_lane(ca, reason)
            logger.info("Pending entry soft-cancel kept in strict rescue lane: %s reason=%s tx_count=%s", ca, reason, tx_count)
        else:
            self._cleanup_candidate(ca)

    async def _execute_jupiter_paper_entry(self, ca: str, pending: dict, entry_quote: JupiterPaperQuote, gate: dict) -> None:
        execution_payload = {**entry_quote.to_payload(), "entryGate": gate}
        if pending.get("entry_tick_price"):
            execution_payload["entryTickPrice"] = float(pending["entry_tick_price"])
            execution_payload["entryTickTimestampUs"] = pending.get("entry_tick_timestamp_us")
        position = await self.paper.execute_entry(
            ca,
            str(pending["tier"]),
            entry_quote.effective_price_usd,
            float(pending["size_usd"]),
            str(pending["decision_id"]),
            token_amount=entry_quote.output_amount,
            execution=execution_payload,
        )
        self.pending_execution_entries.pop(ca, None)
        self.position_monitor.add_position(position)
        self.latest_prices[ca] = entry_quote.effective_price_usd
        payload = {
            "phase": "ENTRY",
            "tokenAddress": ca,
            "positionId": position.id,
            "entryPriceUsd": entry_quote.effective_price_usd,
            "entryAmountUsd": float(pending["size_usd"]),
            "tokenAmount": entry_quote.output_amount,
            "tier": pending["tier"],
            "probability": pending["probability"],
            "reason": pending["reason"],
            "priceSource": entry_quote.source,
            "execution": execution_payload,
            "entryGate": gate,
            "rawDexPriceUsd": self.latest_pair_meta.get(ca, {}).get("priceUsd"),
            "sharedEquityUsd": self.shared_equity.current_equity(),
        }
        await self._send_trade_update_and_record(str(pending["decision_id"]), payload)

    async def _decline_entry_due_to_pause(self, ca: str, decision, reason: str) -> None:
        analysis = self._entry_pause_analysis(ca, {
            "tier": decision.tier.value,
            "probability": decision.probability,
            "reason": decision.reason,
        })
        payload = {
            "ca": ca,
            "tokenAddress": ca,
            "phase": "DECLINE",
            "tier": "DECLINE",
            "probability": float(decision.probability or 0.0),
            "source": "BOT1_V3_LOSS_STREAK_CIRCUIT_BREAKER",
            "sourceLabel": "Bot1 v3.1 Loss-Streak Circuit Breaker",
            "reasons": [reason],
            "analysis": analysis,
            "analysisText": (
                "Entry signal was blocked because recent paper exits are in a loss streak. "
                "The bot is preserving paper equity instead of forcing trades in bad market conditions."
            ),
        }
        decision_id = await self.ledger.record_decision({
            **payload,
            "decision": "DECLINE",
            "reason": reason,
            "dex_liquidity": self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
            "dex_market_cap": self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
            "snapshot": decision.snapshot.__dict__,
        })
        await self._send_decision_and_record(decision_id, payload)
        self._cleanup_candidate(ca)

    async def _resolve_jupiter_entry_when_executable(self, ca: str, size_usd: float) -> tuple[JupiterPaperQuote | None, dict]:
        entry_quote = await self._resolve_jupiter_paper_entry(ca, size_usd)
        if entry_quote is None:
            return None, {"blockReason": "JUPITER_ENTRY_QUOTE_UNAVAILABLE"}
        exit_quote = await self.jupiter.quote_exit(ca, entry_quote.output_amount)
        if exit_quote is None:
            return None, {
                "blockReason": "JUPITER_ROUND_TRIP_EXIT_QUOTE_UNAVAILABLE",
                "entry": entry_quote.to_payload(),
            }
        round_trip_loss_pct = (size_usd - exit_quote.output_amount) / size_usd if size_usd > 0 else 1.0
        max_price_impact_pct = max(float(entry_quote.price_impact_pct), float(exit_quote.price_impact_pct))
        dex_reference_price = float(self.latest_pair_meta.get(ca, {}).get("priceUsd") or 0.0)
        entry_dex_premium_pct = None
        if dex_reference_price > 0 and entry_quote.effective_price_usd > 0:
            entry_dex_premium_pct = (entry_quote.effective_price_usd - dex_reference_price) / dex_reference_price
        gate = {
            "blockReason": None,
            "roundTripLossPct": round_trip_loss_pct * 100.0,
            "maxAllowedRoundTripLossPct": self.config.entry.jupiter_entry_max_round_trip_loss_pct * 100.0,
            "maxPriceImpactPct": max_price_impact_pct,
            "maxAllowedPriceImpactPct": self.config.entry.jupiter_entry_max_price_impact_pct,
            "dexReferencePriceUsd": dex_reference_price if dex_reference_price > 0 else None,
            "entryDexPremiumPct": entry_dex_premium_pct * 100.0 if entry_dex_premium_pct is not None else None,
            "maxAllowedEntryDexPremiumPct": self.config.entry.jupiter_entry_max_dex_premium_pct * 100.0,
            "entryExpectedTokenAmount": entry_quote.expected_output_amount,
            "entryTokenAmountThreshold": entry_quote.output_amount,
            "immediateExitExpectedUsd": exit_quote.expected_output_amount,
            "immediateExitThresholdUsd": exit_quote.output_amount,
            "entryRouteLabels": entry_quote.route_labels,
            "exitRouteLabels": exit_quote.route_labels,
        }
        if self.config.entry.jupiter_entry_gate_enabled:
            if round_trip_loss_pct > self.config.entry.jupiter_entry_max_round_trip_loss_pct:
                gate["blockReason"] = "JUPITER_ENTRY_ROUND_TRIP_TOO_EXPENSIVE"
                return None, gate
            if max_price_impact_pct > self.config.entry.jupiter_entry_max_price_impact_pct:
                gate["blockReason"] = "JUPITER_ENTRY_PRICE_IMPACT_TOO_HIGH"
                return None, gate
            if entry_dex_premium_pct is not None and entry_dex_premium_pct > self.config.entry.jupiter_entry_max_dex_premium_pct:
                gate["blockReason"] = "JUPITER_ENTRY_PRICE_PREMIUM_TOO_HIGH"
                return None, gate
        return entry_quote, gate

    async def _resolve_jupiter_paper_entry(self, ca: str, size_usd: float) -> JupiterPaperQuote | None:
        quote = await self.jupiter.quote_entry(ca, size_usd)
        if quote is not None:
            await self.auto_grader.record_price_observation(
                ca,
                quote.effective_price_usd,
                self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
                self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
                "JUPITER_PAPER_ENTRY",
            )
        return quote

    async def _resolve_jupiter_paper_exit(self, position, fraction: float) -> JupiterPaperQuote | None:
        token_amount = float(position.token_amount or 0.0)
        estimated_token_amount = False
        if token_amount <= 0 and position.entry_price > 0:
            token_amount = float(position.entry_size_usd) / float(position.entry_price)
            estimated_token_amount = True
        sell_amount = token_amount * min(max(float(fraction), 0.0), float(position.remaining_fraction))
        quote = await self.jupiter.quote_exit(position.ca, sell_amount)
        if quote is None:
            return None
        payload = quote.to_payload()
        if estimated_token_amount:
            payload["tokenAmountEstimatedFromLegacyPosition"] = True
        await self.auto_grader.record_price_observation(
            position.ca,
            quote.effective_price_usd,
            self.latest_pair_meta.get(position.ca, {}).get("liquidityUsd", 0),
            self.latest_pair_meta.get(position.ca, {}).get("marketCapUsd", 0),
            "JUPITER_PAPER_EXIT",
        )
        if estimated_token_amount:
            return JupiterPaperQuote(
                side=quote.side,
                input_mint=quote.input_mint,
                output_mint=quote.output_mint,
                input_amount=quote.input_amount,
                output_amount=quote.output_amount,
                effective_price_usd=quote.effective_price_usd,
                expected_output_amount=quote.expected_output_amount,
                slippage_bps=quote.slippage_bps,
                price_impact_pct=quote.price_impact_pct,
                route_labels=[*quote.route_labels, "LEGACY_TOKEN_AMOUNT_ESTIMATED"],
                source=quote.source,
                other_amount_threshold=quote.other_amount_threshold,
            )
        return quote

    def _net_exit_pnl_pct(self, position, fraction: float, received_usd: float) -> float:
        sold_fraction = min(max(float(fraction), 0.0), float(position.remaining_fraction))
        cost_basis = float(position.entry_size_usd) * sold_fraction
        if cost_basis <= 0:
            return 0.0
        return (float(received_usd) - cost_basis) / cost_basis

    def _should_skip_profit_exit_after_jupiter_quote(self, reason: ExitReason, net_pnl_pct: float) -> bool:
        if not self.config.exit.jupiter_profit_exit_guard_enabled:
            return False
        if reason not in {ExitReason.PARTIAL_TP, ExitReason.SOFT_EXIT}:
            return False
        return net_pnl_pct + 1e-12 < float(self.config.exit.jupiter_profit_exit_min_net_pnl_pct)

    def _should_skip_unconfirmed_stop_loss_after_jupiter_quote(self, reason: ExitReason, net_pnl_pct: float) -> bool:
        if reason != ExitReason.STOP_LOSS:
            return False
        if self.config.exit.jupiter_stop_loss_confirm_enabled and net_pnl_pct > float(self.config.exit.stop_loss_pct):
            return True
        if not self.config.exit.jupiter_skip_profitable_stop_loss:
            return False
        return net_pnl_pct > 0.0

    def _should_skip_early_stop_loss_after_jupiter_quote(self, position, reason: ExitReason, net_pnl_pct: float) -> bool:
        if reason != ExitReason.STOP_LOSS:
            return False
        if not self.config.exit.jupiter_stop_loss_min_hold_guard_enabled:
            return False
        age_sec = (datetime.now(timezone.utc) - position.entry_time).total_seconds()
        if age_sec >= float(self.config.exit.stop_loss_min_hold_seconds):
            return False
        return net_pnl_pct > float(self.config.exit.stop_loss_severe_pct)

    def _rollback_unsettled_partial_tp(self, position, note: str | None) -> None:
        if not note:
            return
        position.partial_tps_executed = [
            item for item in position.partial_tps_executed if item.get("key") != note
        ]

    def _record_deferred_exit_quote(self, position_id: str, ca: str, exit_signal, price: float, source: str) -> None:
        now_ts = datetime.now(timezone.utc).timestamp()
        state = self.pending_exit_quote_failures.setdefault(
            position_id,
            {
                "first_seen_ts": now_ts,
                "last_log_ts": 0.0,
                "count": 0,
            },
        )
        state["count"] = int(state.get("count") or 0) + 1
        elapsed_since_log = now_ts - float(state.get("last_log_ts") or 0.0)
        if state["count"] == 1 or elapsed_since_log >= 30.0:
            state["last_log_ts"] = now_ts
            logger.warning(
                "Deferred paper exit until executable Jupiter quote is available: ca=%s position=%s reason=%s "
                "trigger_price=%s fraction=%.4f source=%s attempts=%s",
                ca,
                position_id,
                exit_signal.reason.value,
                price,
                float(exit_signal.fraction_to_sell),
                source,
                state["count"],
            )

    def _sell_pressure_exit(self, snapshot) -> bool:
        if snapshot.buy_tx_count + snapshot.sell_tx_count <= 0:
            return False
        buy_volume = max(float(snapshot.total_buy_volume_sol or 0.0), 1e-12)
        sell_volume = float(snapshot.total_sell_volume_sol or 0.0)
        volume_pressure = sell_volume >= buy_volume * self.config.exit.profit_grab_sell_volume_ratio
        count_pressure = snapshot.sell_tx_count > snapshot.buy_tx_count
        repeated_sells = snapshot.sell_tx_count >= 2
        large_dump_pressure = sell_volume >= buy_volume * self.config.exit.profit_grab_sell_volume_ratio * 1.5
        catastrophic_dump_pressure = sell_volume >= buy_volume * self.config.exit.buy_pressure_guard_large_dump_override_ratio
        if self._buy_pressure_still_present(snapshot) and not catastrophic_dump_pressure:
            return False
        return volume_pressure and (count_pressure or repeated_sells or large_dump_pressure)

    def _buy_pressure_still_present(self, snapshot) -> bool:
        if not self.config.exit.buy_pressure_guard_enabled:
            return False
        if not bool(getattr(snapshot, "buy_pressure_still_present", False)):
            return False
        if float(getattr(snapshot, "buy_pressure_score", 0.0) or 0.0) < self.config.exit.buy_pressure_guard_min_score:
            return False
        if float(getattr(snapshot, "recent_buy_sell_ratio", 0.0) or 0.0) < self.config.exit.buy_pressure_guard_min_recent_ratio:
            return False
        if int(getattr(snapshot, "recent_unique_buyers", 0) or 0) < self.config.exit.buy_pressure_guard_min_recent_buyers:
            return False
        return True

    async def refresh_dynamic_exit_state(self) -> None:
        if not self.config.exit.dynamic_profit_grab_enabled:
            self.consecutive_profitable_exits = 0
            return
        pnls = await self.ledger.get_recent_closed_position_pnls(self.config.exit.dynamic_profit_grab_lookback_trades)
        streak = 0
        for pnl in pnls:
            if pnl > 0:
                streak += 1
                continue
            break
        self.consecutive_profitable_exits = streak
        logger.info(
            "Bot1 dynamic profit-grab state loaded: consecutive_profitable_exits=%s effective_min=%.2f%%",
            self.consecutive_profitable_exits,
            self._effective_profit_grab_min_pnl_pct() * 100.0,
        )

    def _effective_profit_grab_min_pnl_pct(self) -> float:
        base = max(0.0, float(self.config.exit.profit_grab_min_pnl_pct))
        if not self.config.exit.dynamic_profit_grab_enabled:
            return base
        step = max(0.0, float(self.config.exit.dynamic_profit_grab_step_pct))
        cap = max(base, float(self.config.exit.dynamic_profit_grab_max_pnl_pct))
        return min(cap, base + self.consecutive_profitable_exits * step)

    def _record_closed_exit_for_dynamic_state(self, pnl_pct: float) -> None:
        if not self.config.exit.dynamic_profit_grab_enabled:
            return
        if pnl_pct > 0:
            self.consecutive_profitable_exits += 1
        else:
            self.consecutive_profitable_exits = 0
        logger.info(
            "Bot1 dynamic profit-grab state updated: closed_pnl=%.2f%% consecutive_profitable_exits=%s next_effective_min=%.2f%%",
            pnl_pct,
            self.consecutive_profitable_exits,
            self._effective_profit_grab_min_pnl_pct() * 100.0,
        )
        try:
            asyncio.get_running_loop().create_task(self.refresh_adaptive_entry_state())
        except RuntimeError:
            logger.debug("Skipped immediate adaptive entry refresh because no running event loop exists")

    async def adaptive_entry_loop(self) -> None:
        while self.running:
            await asyncio.sleep(max(10, int(self.config.adaptive_entry.refresh_interval_seconds)))
            await self.refresh_adaptive_entry_state()

    async def refresh_adaptive_entry_state(self) -> None:
        if not self.config.adaptive_entry.enabled:
            return
        pnls = await self.ledger.get_recent_closed_position_pnls(self.config.adaptive_entry.lookback_trades)
        state = self.adaptive_entry.evaluate(pnls)
        effective_entry = self.adaptive_entry.entry_config_for(state)
        old_profile = self.adaptive_entry_state.profile
        self.adaptive_entry_state = state
        self._apply_effective_entry_config(effective_entry)
        await self.refresh_loss_streak_entry_pause_state()
        if state.profile != old_profile:
            logger.info(
                "Adaptive entry profile changed: %s -> %s sample=%s win_rate=%.1f%% avg_pnl=%.2f%% pf=%.2f loss_streak=%s win_streak=%s "
                "round_trip_max=%.2f%% pending_age=%ss tier_a_min=%.2f tier_s_min=%.2f fast_rescue=%s",
                old_profile,
                state.profile,
                state.sample_size,
                state.win_rate_pct,
                state.avg_pnl_pct,
                state.profit_factor,
                state.loss_streak,
                state.win_streak,
                effective_entry.jupiter_entry_max_round_trip_loss_pct * 100.0,
                effective_entry.pending_entry_max_age_seconds,
                effective_entry.tier_a_min_probability,
                effective_entry.tier_s_min_probability,
                effective_entry.fast_rescue_entry_enabled,
            )
        else:
            logger.info(
                "Adaptive entry profile active: %s sample=%s win_rate=%.1f%% avg_pnl=%.2f%% pf=%.2f loss_streak=%s win_streak=%s",
                state.profile,
                state.sample_size,
                state.win_rate_pct,
                state.avg_pnl_pct,
                state.profit_factor,
                state.loss_streak,
                state.win_streak,
            )

    async def refresh_loss_streak_entry_pause_state(self) -> None:
        config = self.config.adaptive_entry
        if not config.loss_streak_entry_pause_enabled:
            self.entry_pause_until_ts = 0.0
            self.entry_pause_reason = ""
            self.entry_pause_loss_streak = 0
            return
        threshold = max(1, int(config.loss_streak_entry_pause_after_losses))
        pause_minutes = max(1, int(config.loss_streak_entry_pause_minutes))
        async with aiosqlite.connect(self.config.storage.sqlite_path) as db:
            cursor = await db.execute(
                """
                SELECT final_pnl_pct, exit_time
                FROM positions
                WHERE exit_time IS NOT NULL
                  AND final_pnl_pct IS NOT NULL
                ORDER BY exit_time DESC
                LIMIT ?
                """,
                (max(threshold, int(config.lookback_trades)),),
            )
            rows = await cursor.fetchall()
        streak = 0
        newest_loss_exit_ts = 0.0
        for pnl_pct, exit_time in rows:
            if float(pnl_pct or 0.0) > 0.0:
                break
            if streak == 0:
                try:
                    newest_loss_exit_ts = datetime.fromisoformat(str(exit_time)).timestamp()
                except ValueError:
                    newest_loss_exit_ts = datetime.now(timezone.utc).timestamp()
            streak += 1
        self.entry_pause_loss_streak = streak
        if streak < threshold or newest_loss_exit_ts <= 0.0:
            if self.entry_pause_until_ts > 0:
                logger.info("Loss-streak entry pause cleared: streak=%s threshold=%s", streak, threshold)
            self.entry_pause_until_ts = 0.0
            self.entry_pause_reason = ""
            return
        until_ts = newest_loss_exit_ts + pause_minutes * 60
        now_ts = datetime.now(timezone.utc).timestamp()
        if until_ts <= now_ts:
            self.entry_pause_until_ts = 0.0
            self.entry_pause_reason = ""
            return
        self.entry_pause_until_ts = until_ts
        self.entry_pause_reason = "LOSS_STREAK_CIRCUIT_BREAKER"
        logger.warning(
            "Loss-streak entry pause active: streak=%s threshold=%s until=%s",
            streak,
            threshold,
            datetime.fromtimestamp(until_ts, timezone.utc).isoformat(),
        )

    def _entry_pause_reason(self, now_ts: float | None = None) -> str | None:
        until_ts = float(getattr(self, "entry_pause_until_ts", 0.0) or 0.0)
        if until_ts <= 0.0:
            return None
        now_ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
        if until_ts <= now_ts:
            self.entry_pause_until_ts = 0.0
            self.entry_pause_reason = ""
            return None
        minutes_left = max(1, int((until_ts - now_ts + 59) // 60))
        return f"LOSS_STREAK_CIRCUIT_BREAKER_{minutes_left}M_LEFT"

    def _entry_pause_analysis(self, ca: str, pending_or_decision: dict) -> dict:
        until_ts = float(getattr(self, "entry_pause_until_ts", 0.0) or 0.0)
        until_text = datetime.fromtimestamp(until_ts, timezone.utc).isoformat() if until_ts > 0 else None
        return {
            "ca": ca,
            "lossStreak": int(getattr(self, "entry_pause_loss_streak", 0) or 0),
            "pauseUntilUtc": until_text,
            "pauseAfterLosses": int(self.config.adaptive_entry.loss_streak_entry_pause_after_losses),
            "pauseMinutes": int(self.config.adaptive_entry.loss_streak_entry_pause_minutes),
            "originalTier": pending_or_decision.get("tier"),
            "originalProbability": pending_or_decision.get("probability"),
            "originalReason": pending_or_decision.get("reason"),
            "message": "New entries are paused after a loss streak to avoid compounding losses in unfavorable conditions.",
        }

    def _apply_effective_entry_config(self, entry_config: EntryConfig) -> None:
        self.config = replace(self.config, entry=entry_config)
        self.entry_engine.config = entry_config
        self.entry_engine.confluence.config = entry_config

    def _has_open_position(self, ca: str) -> bool:
        return any(position.ca == ca for position in self.paper.positions.values())

    def _set_stop_loss_cooldown(self, ca: str) -> None:
        minutes = int(self.config.entry.stop_loss_reentry_cooldown_minutes)
        if minutes <= 0:
            return
        until_ts = datetime.now(timezone.utc).timestamp() + (minutes * 60)
        self.stop_loss_cooldowns[ca] = until_ts
        logger.info("Stop-loss cooldown set for %s until %s", ca, datetime.fromtimestamp(until_ts, timezone.utc).isoformat())

    def _stop_loss_cooldown_reason(self, ca: str) -> str | None:
        until_ts = float(self.stop_loss_cooldowns.get(ca) or 0.0)
        if until_ts <= 0:
            return None
        now_ts = datetime.now(timezone.utc).timestamp()
        if until_ts <= now_ts:
            self.stop_loss_cooldowns.pop(ca, None)
            return None
        minutes_left = max(1, int((until_ts - now_ts + 59) // 60))
        return f"STOP_LOSS_REENTRY_COOLDOWN_{minutes_left}M_LEFT"

    async def _send_stop_loss_cooldown_decline(self, ca: str, reason: str) -> None:
        payload = {
            "ca": ca,
            "tokenAddress": ca,
            "phase": "DECLINE",
            "tier": "DECLINE",
            "probability": 0.001,
            "source": "BOT1_V3_RISK_GUARD",
            "sourceLabel": "Bot1 v3.1 Risk Guard",
            "reasons": [reason],
            "analysisText": (
                "This CA recently hit stop-loss. Re-entry is blocked temporarily so one unstable token "
                "cannot drain shared paper equity through repeated attempts."
            ),
        }
        decision_id = await self.ledger.record_decision({
            **payload,
            "decision": "DECLINE",
            "reason": reason,
            "dex_liquidity": self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
            "dex_market_cap": self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
        })
        await self._send_decision_and_record(decision_id, payload)

    def _decline_allows_rescue(self, reason: str, tx_count: int) -> bool:
        if not self.config.entry.rescue_enabled or tx_count <= 0:
            return False
        hard_prefixes = (
            "ADVERSARIAL_PATTERN:",
            "HONEYPOT_SCORE_",
            "HARD_REJECT_",
            "GOPLUS_",
            "DEXSCREENER_",
            "LIQUIDITY_",
            "LOSS_STREAK_",
            "STOP_LOSS_",
            "PENDING_ENTRY_HONEYPOT_",
            "PENDING_ENTRY_WHALE_",
            "PENDING_ENTRY_PRICE_IMPACT_",
        )
        if reason.startswith(hard_prefixes):
            return False
        hard_reasons = {
            "GOPLUS_HONEYPOT_CONFIRMED",
            "LIQUIDITY_BELOW_MINIMUM",
            "DEXSCREENER_PAIR_NOT_FOUND",
            "PENDING_ENTRY_REVALIDATION_DECLINED",
        }
        return reason not in hard_reasons

    def _keep_candidate_in_rescue_lane(self, ca: str, reason: str) -> None:
        state = self.entry_engine.candidates.get(ca) or self.entry_engine.register_signal(ca)
        state.entered = False
        state.declined = True
        state.decline_reason = reason
        state.declined_at = datetime.now(timezone.utc)

    def _rescue_window_expired(self, state, now: datetime) -> bool:
        if not self.config.entry.rescue_enabled or state.declined_at is None:
            return True
        age_sec = (now - state.declined_at).total_seconds()
        return age_sec > self.config.entry.rescue_window_seconds

    def _cleanup_candidate(self, ca: str) -> None:
        self.pending_execution_entries.pop(ca, None)
        self.websocket.untrack_ca(ca)
        self.entry_engine.forget(ca)
        self.order_flow.clear_buffer(ca)

    async def health_alert_loop(self) -> None:
        while self.running:
            await asyncio.sleep(5)
            statuses = {"telegram": self.listener.connected, "helius": self.websocket.connected}
            for name, status in statuses.items():
                if status != self.last_health.get(name):
                    self.last_health[name] = status
                    logger.info("%s %s", name.capitalize(), "connected" if status else "disconnected")

    async def candidate_timeout_loop(self) -> None:
        while self.running:
            await asyncio.sleep(5)
            await self.timeout_pending_candidates_once()

    async def timeout_pending_candidates_once(self) -> None:
        now = datetime.now(timezone.utc)
        now_ts = now.timestamp()
        for ca, pending in list(self.pending_execution_entries.items()):
            stale_reason, stale_analysis = self._pending_entry_stale_block_reason(ca, pending, now_ts)
            if stale_reason:
                await self._cancel_pending_execution_entry(ca, stale_reason, stale_analysis)
        for ca, state in list(self.entry_engine.candidates.items()):
            if state.entered:
                if ca in self.pending_execution_entries:
                    continue
                self.entry_engine.forget(ca)
                continue
            if state.declined:
                if self._rescue_window_expired(state, now):
                    logger.info("Candidate rescue window expired: %s reason=%s", ca, state.decline_reason)
                    self._cleanup_candidate(ca)
                continue
            age_sec = (now - state.first_seen).total_seconds()
            if age_sec < self.config.entry.candidate_timeout_seconds:
                continue
            snapshot = self.order_flow.get_snapshot(ca)
            tx_count = len(self.order_flow.buffers.get(ca, []))
            reason = "CANDIDATE_TIMEOUT_NO_TICK_CONFIRMATION" if tx_count == 0 else "CANDIDATE_TIMEOUT_NO_ENTRY_CONFIRMATION"
            payload = {
                "ca": ca,
                "tokenAddress": ca,
                "phase": "DECLINE",
                "tier": "DECLINE",
                "probability": 0.001,
                "source": "BOT1_V3_TIMEOUT_GUARD",
                "sourceLabel": "Bot1 v3.1 Candidate Timeout Guard",
                "reasons": [reason],
                "analysis": {
                    "tier": "DECLINE",
                    "probability": 0.001,
                    "uniqueBuyers": snapshot.unique_buy_wallets,
                    "uniqueSellers": snapshot.unique_sell_wallets,
                    "whaleConcentrationPct": snapshot.whale_concentration_pct,
                    "txVelocityPerSec": snapshot.tx_velocity_per_sec,
                    "suspiciousPatterns": snapshot.suspicious_patterns,
                },
                "analysisText": (
                    f"Candidate aged {age_sec:.0f}s without enough tick-level confirmation. "
                    f"Observed ticks in rolling buffer: {tx_count}. Forced final decline to avoid silent monitoring."
                ),
            }
            logger.info("Candidate timeout decline: %s reason=%s tx_count=%s", ca, reason, tx_count)
            decision_id = await self.ledger.record_decision({
                **payload,
                "decision": "DECLINE",
                "reason": reason,
                "snapshot": snapshot.__dict__,
                "dex_liquidity": self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
                "dex_market_cap": self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
            })
            baseline_price = self.latest_pair_meta.get(ca, {}).get("priceUsd", 0)
            await self.auto_grader.record_price_observation(
                ca,
                baseline_price,
                self.latest_pair_meta.get(ca, {}).get("liquidityUsd", 0),
                self.latest_pair_meta.get(ca, {}).get("marketCapUsd", 0),
                "DEXSCREENER_DECISION_BASELINE",
            )
            await self._send_decision_and_record(decision_id, payload)
            state.declined = True
            state.decline_reason = reason
            state.declined_at = now
            if self._decline_allows_rescue(reason, tx_count):
                logger.info("Candidate timeout soft-decline kept in rescue lane: %s tx_count=%s", ca, tx_count)
            else:
                self._cleanup_candidate(ca)

    async def on_telegram_command(self, command: str, post: dict) -> str:
        base_command = command.split("@", 1)[0]
        if base_command == "/equity":
            return "\n".join([
                "SHARED PAPER EQUITY",
                f"Equity: ${self.shared_equity.current_equity():.2f}",
                "Mode: PAPER_ONLY / no live funds",
            ])
        if base_command == "/review":
            return await self.build_review_report()
        tracked = list(self.websocket.callbacks.keys())
        latest = tracked[-6:]
        summary = await self.ledger.get_daily_summary(datetime.now(timezone.utc))
        lines = [
            "BOT1 v3.1 status",
            f"Command: {command}",
            f"Telegram: {'OK' if self.listener.connected else 'DOWN'}",
            f"Helius: {'OK' if self.websocket.connected else 'DOWN'}",
            (
                "Adaptive entry: "
                f"{self.adaptive_entry_state.profile} "
                f"(WR {self.adaptive_entry_state.win_rate_pct:.1f}%, "
                f"avg {self.adaptive_entry_state.avg_pnl_pct:.2f}%, "
                f"loss streak {self.adaptive_entry_state.loss_streak}, "
                f"win streak {self.adaptive_entry_state.win_streak})"
            ),
            f"Entry round-trip max: {self.config.entry.jupiter_entry_max_round_trip_loss_pct * 100.0:.2f}%",
            f"Pending max age: {self.config.entry.pending_entry_max_age_seconds}s",
            f"Tracked CAs: {len(tracked)}",
            f"Open paper positions: {len(self.paper.positions)}",
            f"Pending execution entries: {len(self.pending_execution_entries)}",
            f"Today decisions: {summary.get('decisions', 0)}",
            f"Shared paper equity: ${self.shared_equity.current_equity():.2f}",
            "Mode: PAPER_TRADING / no live funds",
        ]
        if latest:
            lines.append("Recent tracked:")
            lines.extend(f"- {ca}" for ca in latest)
        return "\n".join(lines)

    async def build_review_report(self) -> str:
        """Build a concise paper-trading review for the Telegram /review command."""
        wib = timezone(timedelta(hours=7))
        now_wib = datetime.now(wib)
        rows = await self._load_review_positions()
        closed = [row for row in rows if row.get("exit_time")]
        open_rows = [row for row in rows if not row.get("exit_time")]
        for row in closed:
            row["_exit_wib"] = self._parse_review_time(row.get("exit_time"), wib)
        closed = [row for row in closed if row.get("_exit_wib") is not None]
        today_rows = [row for row in closed if row["_exit_wib"].date() == now_wib.date()]
        today = self._summarize_review_positions(today_rows)
        all_time = self._summarize_review_positions(closed)
        latest = sorted(closed, key=lambda item: item["_exit_wib"], reverse=True)[:5]
        pause_reason = self._entry_pause_reason()
        lines = [
            "BOT1 PAPER REVIEW",
            f"Time: {now_wib.strftime('%d %b %Y %H:%M:%S WIB')}",
            "PnL source: Jupiter executable paper quotes incl. configured slippage",
            "",
            "TODAY WIB",
            f"Realized PnL: ${today['pnl_usd']:.2f}",
            f"Trades: {today['trades']} ({today['wins']}W / {today['losses']}L)",
            f"Win rate: {today['win_rate_pct']:.1f}%",
            f"Avg PnL: {today['avg_pnl_pct']:.2f}%",
            "",
            "EQUITY",
            f"Shared equity: ${self.shared_equity.current_equity():.2f}",
            f"Bot1 all-time realized: ${all_time['pnl_usd']:.2f}",
            "",
            "SYSTEM",
            f"Open positions: {len(open_rows)}",
            f"Pending entries: {len(self.pending_execution_entries)}",
            f"Tracked CAs: {len(self.websocket.callbacks)}",
            f"Telegram: {'OK' if self.listener.connected else 'DOWN'}",
            f"Helius: {'OK' if self.websocket.connected else 'DOWN'}",
            (
                "Adaptive entry: "
                f"{self.adaptive_entry_state.profile} "
                f"(loss streak {self.adaptive_entry_state.loss_streak}, win streak {self.adaptive_entry_state.win_streak})"
            ),
            f"Entry circuit breaker: {pause_reason or 'OFF'}",
            f"Profit-grab min now: {self._effective_profit_grab_min_pnl_pct() * 100.0:.1f}%",
        ]
        if latest:
            lines.extend(["", "LAST CLOSED"])
            for row in latest:
                lines.append(
                    " ".join([
                        row["_exit_wib"].strftime("%H:%M"),
                        str(row.get("exit_reason") or "EXIT"),
                        f"{float(row.get('final_pnl_pct') or 0.0):+.2f}%",
                        f"(${self._review_position_pnl_usd(row):+.2f})",
                        self._short_ca(str(row.get("ca") or "N/A")),
                    ])
                )
        lines.extend(["", "Mode: PAPER_ONLY / no live funds"])
        return "\n".join(lines)

    async def _load_review_positions(self) -> list[dict]:
        async with aiosqlite.connect(self.config.storage.sqlite_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, ca, tier, entry_time, entry_price, entry_size_usd,
                       exit_time, exit_price, final_pnl_pct, exit_reason,
                       peak_pnl_pct, remaining_fraction
                FROM positions
                ORDER BY COALESCE(exit_time, entry_time) DESC
                """
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _parse_review_time(value: object, tz: timezone) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value)).astimezone(tz)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _review_position_pnl_usd(row: dict) -> float:
        return float(row.get("entry_size_usd") or 0.0) * float(row.get("final_pnl_pct") or 0.0) / 100.0

    def _summarize_review_positions(self, rows: list[dict]) -> dict:
        wins = [row for row in rows if float(row.get("final_pnl_pct") or 0.0) > 0.0]
        pnl_usd = sum(self._review_position_pnl_usd(row) for row in rows)
        avg_pnl_pct = sum(float(row.get("final_pnl_pct") or 0.0) for row in rows) / len(rows) if rows else 0.0
        return {
            "trades": len(rows),
            "wins": len(wins),
            "losses": max(len(rows) - len(wins), 0),
            "win_rate_pct": len(wins) / len(rows) * 100.0 if rows else 0.0,
            "pnl_usd": pnl_usd,
            "avg_pnl_pct": avg_pnl_pct,
        }

    @staticmethod
    def _short_ca(ca: str) -> str:
        if len(ca) <= 14:
            return ca
        return f"{ca[:6]}...{ca[-6:]}"

    async def send_daily_summary(self) -> None:
        summary = await self.ledger.get_daily_summary(datetime.now(timezone.utc))
        await self.broadcaster.send_alert(f"Daily summary: {summary}")

    async def reconcile_stale_accepts_on_start(self) -> None:
        """Close accepted-only candidates left pending by a prior restart."""
        cutoff = datetime.now(timezone.utc).timestamp() - self.config.entry.candidate_timeout_seconds
        async with aiosqlite.connect(self.config.storage.sqlite_path) as db:
            cursor = await db.execute(
                """
                WITH last_accept AS (
                  SELECT ca, MAX(timestamp) AS accepted_at
                  FROM decisions
                  WHERE decision = 'ACCEPT_MONITOR'
                  GROUP BY ca
                ),
                final_after AS (
                  SELECT DISTINCT la.ca
                  FROM last_accept la
                  JOIN decisions d
                    ON d.ca = la.ca
                   AND d.timestamp > la.accepted_at
                   AND d.decision IN ('DECLINE', 'ENTRY')
                )
                SELECT la.ca, la.accepted_at
                FROM last_accept la
                LEFT JOIN final_after fa ON fa.ca = la.ca
                WHERE fa.ca IS NULL
                """
            )
            rows = await cursor.fetchall()
        for ca, accepted_at in rows:
            try:
                accepted_ts = datetime.fromisoformat(str(accepted_at)).timestamp()
            except ValueError:
                continue
            if accepted_ts > cutoff:
                continue
            reason = "CANDIDATE_TIMEOUT_RECONCILED_AFTER_RESTART"
            await self.ledger.record_decision({
                "ca": ca,
                "tokenAddress": ca,
                "phase": "DECLINE",
                "decision": "DECLINE",
                "tier": "DECLINE",
                "probability": 0.001,
                "reason": reason,
                "reasons": [reason],
                "source": "BOT1_V3_STARTUP_RECONCILE",
            })
            logger.info("Reconciled stale accepted candidate after restart: %s", ca)

    async def restore_stop_loss_cooldowns_on_start(self) -> None:
        """Restore recent stop-loss cooldowns so restarts cannot re-enter the same failed CA immediately."""
        minutes = int(self.config.entry.stop_loss_reentry_cooldown_minutes)
        if minutes <= 0:
            return
        now_ts = datetime.now(timezone.utc).timestamp()
        rows = []
        async with aiosqlite.connect(self.config.storage.sqlite_path) as db:
            cursor = await db.execute(
                """
                SELECT ca, MAX(exit_time) AS last_stop_loss_at
                FROM positions
                WHERE exit_reason = 'STOP_LOSS'
                  AND exit_time IS NOT NULL
                GROUP BY ca
                """
            )
            rows = await cursor.fetchall()
        for ca, exit_time in rows:
            try:
                exit_ts = datetime.fromisoformat(str(exit_time)).timestamp()
            except ValueError:
                continue
            until_ts = exit_ts + (minutes * 60)
            if until_ts > now_ts:
                self.stop_loss_cooldowns[str(ca)] = until_ts
        if self.stop_loss_cooldowns:
            logger.info("Restored %s stop-loss cooldown(s) from ledger", len(self.stop_loss_cooldowns))

    async def restore_open_positions_on_start(self) -> None:
        """Restore open paper positions so a restart keeps monitoring them."""
        positions = await self.ledger.get_open_positions()
        for position in positions:
            self.paper.positions[position.id] = position
            self.position_monitor.add_position(position)
            self.latest_prices[position.ca] = position.entry_price
            try:
                pair = await self.dex.fetch_pair(position.ca)
            except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
                logger.warning("Could not refresh restored position pair %s: %s", position.ca, exc)
                pair = None
            if pair is not None and pair.price_usd > 0:
                self.latest_prices[position.ca] = pair.price_usd
                self.latest_pair_meta[position.ca] = {
                    "liquidityUsd": pair.liquidity_usd,
                    "marketCapUsd": pair.market_cap_usd,
                    "priceUsd": pair.price_usd,
                }
                self.websocket.track_ca(position.ca, self.on_transaction, mention_addresses=[pair.pair_address])
            else:
                self.websocket.track_ca(position.ca, self.on_transaction)
        if positions:
            logger.info("Restored %s open paper position(s) from ledger", len(positions))

    async def shutdown(self) -> None:
        self.running = False
        self.auto_grader.running = False
        for position_id, position in list(self.paper.positions.items()):
            exit_price = self.latest_prices.get(position.ca, position.entry_price)
            exit_quote = await self._resolve_jupiter_paper_exit(position, position.remaining_fraction)
            if exit_quote is not None:
                result = await self.paper.execute_exit(
                    position_id,
                    exit_price,
                    ExitReason.FORCED_CLOSE,
                    position.remaining_fraction,
                    received_usd=exit_quote.output_amount,
                    execution=exit_quote.to_payload(),
                )
                result["priceSource"] = exit_quote.source
            else:
                result = await self.paper.execute_exit(position_id, exit_price, ExitReason.FORCED_CLOSE, position.remaining_fraction)
                result["priceSource"] = "FALLBACK_LAST_PRICE_NO_JUPITER_QUOTE"
            result["phase"] = "FORCED_CLOSE"
            result["sharedEquityUsd"] = self.shared_equity.record_realized_pnl(
                "bot1",
                position_id,
                position.ca,
                "FORCED_CLOSE",
                float(result.get("pnlUsd") or 0.0),
                float(result.get("pnlPct") or 0.0),
                result,
            )
            await self._send_trade_update_and_record(position_id, result)
        logger.info("BOT1 v3.1 shutdown: flushed state and closed paper positions if needed.")


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


async def amain() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/development.yaml")
    args = parser.parse_args()
    setup_logging()
    bot = Bot1v3(load_config(args.config))
    loop = asyncio.get_running_loop()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda: asyncio.create_task(bot.shutdown()))
            except NotImplementedError:
                pass
    await bot.start()


if __name__ == "__main__":
    asyncio.run(amain())
