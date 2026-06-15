from __future__ import annotations

import html
import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp

from bot1_v3_latest.config import TelegramConfig

logger = logging.getLogger(__name__)


class TelegramBroadcasterAdapter:
    """Telegram-only notification interface with optional wrapping of an existing broadcaster object."""

    def __init__(self, config: TelegramConfig, existing_broadcaster: Any | None = None) -> None:
        self.config = config
        self.existing = existing_broadcaster
        self.token = config.bot_token()
        self.chat_id = config.chat_id()

    async def send_alert(self, message: str) -> None:
        await self.send_alert_with_result(message)

    async def send_alert_with_result(self, message: str) -> dict[str, Any]:
        existing = await self._call_existing_result(["send_alert", "sendAlert", "publish_alert", "notify"], message)
        if existing:
            return existing
        bridged = await self._send_via_old_bridge_result({"phase": "ALERT", "instrument": "SYSTEM", "reasons": ["SYSTEM_ALERT"], "analysisText": message})
        if bridged:
            return bridged
        return await self._send_text_result(message)

    async def send_decision(self, decision_payload: dict) -> None:
        await self.send_decision_with_result(decision_payload)

    async def send_decision_with_result(self, decision_payload: dict) -> dict[str, Any]:
        decision_payload = _with_token_links(decision_payload)
        existing = await self._call_existing_result(["send_decision", "publish_decision", "notify"], decision_payload)
        if existing:
            return existing
        bridged = await self._send_via_old_bridge_result(decision_payload)
        if bridged:
            return bridged
        return await self._send_text_result(format_decision_message(decision_payload), parse_mode=self.config.parse_mode)

    async def send_trade_update(self, trade_payload: dict) -> None:
        await self.send_trade_update_with_result(trade_payload)

    async def send_trade_update_with_result(self, trade_payload: dict) -> dict[str, Any]:
        trade_payload = _with_token_links(trade_payload)
        existing = await self._call_existing_result(["send_trade_update", "publish_entry", "publish_exit", "notify"], trade_payload)
        if existing:
            return existing
        bridged = await self._send_via_old_bridge_result(trade_payload)
        if bridged:
            return bridged
        text = format_trade_message(trade_payload)
        parse_mode = None if text.startswith(("📤 BOT1 |", "🟢 BOT1 |", "🔴 BOT1 |", "🟠 BOT1 |")) else self.config.parse_mode
        return await self._send_text_result(text, parse_mode=parse_mode)

    async def send_error(self, error_payload: dict) -> None:
        await self.send_error_with_result(error_payload)

    async def send_error_with_result(self, error_payload: dict) -> dict[str, Any]:
        error_payload = _with_token_links(error_payload)
        existing = await self._call_existing_result(["send_error", "publish_error", "notify"], error_payload)
        if existing:
            return existing
        bridge_payload = _error_bridge_payload(error_payload)
        if _has_real_ca(bridge_payload):
            bridged = await self._send_via_old_bridge_result(bridge_payload)
            if bridged:
                return bridged
        return await self._send_text_result(format_error_message(error_payload), parse_mode=self.config.parse_mode)

    async def _call_existing(self, names: list[str], payload: Any) -> bool:
        return bool(await self._call_existing_result(names, payload))

    async def _call_existing_result(self, names: list[str], payload: Any) -> dict[str, Any] | None:
        if self.existing is None:
            return None
        for name in names:
            method = getattr(self.existing, name, None)
            if not method:
                continue
            result = method(payload)
            if hasattr(result, "__await__"):
                result = await result
            return {"ok": True, "provider": "existing", "result": result}
        return None

    async def _send_via_old_bridge(self, payload: dict[str, Any]) -> bool:
        return bool(await self._send_via_old_bridge_result(payload))

    async def _send_via_old_bridge_result(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.config.use_old_broadcaster_bridge:
            return None
        try:
            script = _resolve_path(self.config.old_broadcaster_bridge_script)
            old_repo = _resolve_path(self.config.old_repo_path)
            env = os.environ.copy()
            env["OBSIDIAN_REPO_PATH"] = str(old_repo)
            env["TELEGRAM_BRIDGE_TIMEOUT_MS"] = str(int(self.config.old_bridge_timeout_sec * 1000))
            if self.token:
                env[self.config.bot_token_env] = self.token
                env["TELEGRAM_BOT_TOKEN"] = self.token
            if self.chat_id:
                env[self.config.chat_id_env] = self.chat_id
                env["TELEGRAM_CHAT_ID"] = self.chat_id
            process = await asyncio.create_subprocess_exec(
                "node",
                str(script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(json.dumps(payload, default=str).encode("utf-8")),
                    timeout=self.config.old_bridge_timeout_sec + 5,
                )
            except asyncio.TimeoutError:
                process.kill()
                await process.communicate()
                raise
            if process.returncode != 0:
                raise RuntimeError(_decode_process_error(stderr, stdout))
            data = json.loads(stdout.decode("utf-8") or "{}")
            if not data.get("ok"):
                raise RuntimeError(str(data.get("error") or "old Telegram broadcaster bridge returned not ok"))
            return {
                "ok": True,
                "provider": "old_bridge",
                "chat_id": data.get("chatId") or self.chat_id,
                "message_id": data.get("messageId"),
                "text": data.get("text") or data.get("textPreview"),
                "parse_mode": None,
                "raw": data,
            }
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
            logger.warning("Old Telegram broadcaster bridge failed, using Python fallback: %s", exc)
            return None

    async def _send_text(self, text: str) -> None:
        await self._send_text_result(text)

    async def _send_text_result(self, text: str, parse_mode: str | None = None) -> dict[str, Any]:
        if not self.token or not self.chat_id:
            logger.warning("Telegram alert skipped because token/chat_id is not configured")
            return {"ok": False, "provider": "python", "status": "SKIPPED_MISSING_CONFIG", "text": text, "parse_mode": parse_mode}
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        data = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": str(self.config.disable_web_page_preview).lower(),
        }
        if parse_mode:
            data["parse_mode"] = parse_mode
        async with aiohttp.ClientSession() as session:
            for attempt in range(2):
                async with session.post(url, data=data, timeout=15) as response:
                    if response.status < 300:
                        body = await response.json()
                        return {
                            "ok": bool(body.get("ok", True)),
                            "provider": "python",
                            "chat_id": self.chat_id,
                            "message_id": (body.get("result") or {}).get("message_id"),
                            "text": text,
                            "parse_mode": parse_mode,
                            "raw": body,
                        }
                    body = await response.text()
                    if response.status == 429 and attempt == 0:
                        await asyncio.sleep(_retry_after(body))
                        continue
                    raise RuntimeError(f"Telegram sendMessage failed HTTP {response.status}: {body[:300]}")
        return {"ok": False, "provider": "python", "status": "SEND_FAILED", "text": text, "parse_mode": parse_mode}

    async def edit_message_text(self, chat_id: str, message_id: int, text: str, parse_mode: str | None = None) -> dict[str, Any]:
        if not self.token:
            logger.warning("Telegram edit skipped because token is not configured")
            return {"ok": False, "status": "SKIPPED_MISSING_CONFIG"}
        url = f"https://api.telegram.org/bot{self.token}/editMessageText"
        data = {
            "chat_id": str(chat_id),
            "message_id": str(message_id),
            "text": text,
            "disable_web_page_preview": str(self.config.disable_web_page_preview).lower(),
        }
        if parse_mode:
            data["parse_mode"] = parse_mode
        async with aiohttp.ClientSession() as session:
            async with session.post(url, data=data, timeout=15) as response:
                body_text = await response.text()
                if response.status < 300:
                    try:
                        body = json.loads(body_text)
                    except json.JSONDecodeError:
                        body = {"ok": True, "raw": body_text}
                    return {"ok": bool(body.get("ok", True)), "provider": "python", "chat_id": str(chat_id), "message_id": int(message_id), "text": text, "parse_mode": parse_mode, "raw": body}
                raise RuntimeError(f"Telegram editMessageText failed HTTP {response.status}: {body_text[:300]}")


def format_decision_message(payload: dict) -> str:
    ca = html.escape(str(payload.get("tokenAddress") or payload.get("instrument") or "N/A"))
    phase = html.escape(str(payload.get("phase") or "DECISION"))
    tier = html.escape(str(payload.get("tier") or payload.get("analysis", {}).get("tier") or "N/A"))
    probability = payload.get("probability") or payload.get("analysis", {}).get("probability")
    reasons = payload.get("reasons") or []
    reason_text = ", ".join(str(item) for item in reasons[:5]) or "N/A"
    prob_text = f"{float(probability) * 100:.1f}%" if isinstance(probability, (int, float)) else "N/A"
    analysis = payload.get("analysis") or {}
    test_mode = payload.get("testMode") or {}
    liquidity = _money(payload.get("liquidityUsd") or payload.get("dex_liquidity") or analysis.get("liquidityUsd"))
    market_cap = _money(payload.get("marketCapUsd") or payload.get("dex_market_cap") or analysis.get("marketCapUsd"))
    whale = _pct(analysis.get("whaleConcentrationPct"))
    buyers = analysis.get("uniqueBuyers") or analysis.get("unique_buy_wallets")
    if str(phase).upper() == "ENTRY" and test_mode.get("confirmationOnly"):
        prefix = "🧪 ENTRY CONFIRMATION REQUESTED"
    else:
        prefix = {
            "WATCH": "🟡 WATCHING CA",
            "DECLINE": "❌ DECLINED",
            "ENTRY": "✅ PAPER ENTRY CANDIDATE",
            "FAKE_PUMP": "⚠️ FAKE PUMP DETECTED",
            "AUTO_GRADE": "🧠 BOT1 AUTO GRADE",
        }.get(str(phase).upper(), f"BOT1 v3.1 {phase}")
    lines = [
        f"<b>{prefix}</b>",
        f"CA: <code>{ca}</code>",
        f"Tier: <b>{tier}</b>",
        f"Bayesian probability: <b>{prob_text}</b>",
    ]
    dex_url = payload.get("dexScreenerUrl") or _dexscreener_url(ca)
    if dex_url:
        lines.append(f"DexScreener: {html.escape(str(dex_url))}")
    if liquidity != "N/A":
        lines.append(f"Liquidity: <b>{liquidity}</b>")
    if market_cap != "N/A":
        lines.append(f"Market Cap: <b>{market_cap}</b>")
    if whale != "N/A":
        lines.append(f"Whale concentration: <b>{whale}</b>")
    if buyers is not None:
        lines.append(f"Unique buyers: <b>{html.escape(str(buyers))}</b>")
    if str(phase).upper() == "AUTO_GRADE":
        grade = analysis
        decision = grade.get("decision")
        classification = grade.get("classification")
        feedback = grade.get("feedbackLabel")
        score = grade.get("score")
        if decision:
            lines.append(f"Decision: <b>{html.escape(str(decision))}</b>")
        if classification:
            suffix = f" / {html.escape(str(feedback))}" if feedback else ""
            lines.append(f"Classification: <b>{html.escape(str(classification))}</b>{suffix}")
        if isinstance(score, (int, float)):
            lines.append(f"Score: <b>{int(score):+d}</b> / -6..+6")
    if test_mode.get("confirmationOnly"):
        would_size = test_mode.get("wouldEntryAmountUsd")
        if isinstance(would_size, (int, float)):
            lines.append(f"Would entry size: <b>${float(would_size):.2f}</b>")
        lines.append("Paper order: <b>SUPPRESSED</b>")
    lines.append(f"Reason: {html.escape(reason_text)}")
    if payload.get("analysisText"):
        lines.append(html.escape(str(payload["analysisText"])[:700]))
    return "\n".join(lines)


def format_trade_message(payload: dict) -> str:
    phase_raw = str(payload.get("phase") or payload.get("event") or "TRADE_UPDATE")
    if _is_exit_update(phase_raw, payload):
        return _format_bridge_style_exit_message(payload, phase_raw)

    phase = html.escape(phase_raw)
    ca = html.escape(str(payload.get("tokenAddress") or payload.get("ca") or payload.get("instrument") or "N/A"))
    pnl = _first_present(payload, "pnlPct", "pnl_pct")
    pnl_text = f"{float(pnl):.2f}%" if isinstance(pnl, (int, float)) else "N/A"
    peak_pnl = _first_present(payload, "peakPnlPct", "peak_pnl_pct")
    peak_pnl_text = f"{float(peak_pnl):.1f}%" if isinstance(peak_pnl, (int, float)) else "N/A"
    peak_capture = _first_present(payload, "peakCapturePct", "peak_capture_pct")
    peak_capture_text = f"{float(peak_capture):.1f}%" if isinstance(peak_capture, (int, float)) else "N/A"
    prefix = {
        "ENTRY": "✅ PAPER ENTRY",
        "PARTIAL_TP": "🟢 PARTIAL TP",
        "EXIT": "🔵 PAPER EXIT",
        "STOP_LOSS": "🔴 STOP LOSS",
        "TIMEOUT": "⏱️ TIMEOUT EXIT",
        "SOFT_EXIT": "🟠 SOFT EXIT",
    }.get(str(phase).upper(), f"BOT1 v3.1 {phase}")
    entry = payload.get("entryPriceUsd") or payload.get("entry_price")
    exit_price = payload.get("exitPriceUsd") or payload.get("exit_price")
    size = payload.get("entryAmountUsd") or payload.get("size_usd")
    tier = payload.get("tier")
    lines = [f"<b>{prefix}</b>", f"CA: <code>{ca}</code>"]
    dex_url = payload.get("dexScreenerUrl") or _dexscreener_url(ca)
    if dex_url:
        lines.append(f"DexScreener: {html.escape(str(dex_url))}")
    if tier:
        lines.append(f"Tier: <b>{html.escape(str(tier))}</b>")
    if entry is not None:
        lines.append(f"Entry: <b>{html.escape(str(entry))}</b>")
    if exit_price is not None:
        lines.append(f"Exit: <b>{html.escape(str(exit_price))}</b>")
    if size is not None:
        lines.append(f"Size: <b>${float(size):.2f}</b>")
    if payload.get("tokenAmount") is not None:
        lines.append(f"Token amount: <b>{float(payload.get('tokenAmount')):.6g}</b>")
    lines.append(f"PnL: <b>{pnl_text}</b>")
    if payload.get("slippageBps") is not None:
        lines.append(f"Jupiter slippage: <b>{html.escape(str(payload.get('slippageBps')))} bps</b>")
    if payload.get("priceImpactPct") is not None:
        lines.append(f"Jupiter impact: <b>{float(payload.get('priceImpactPct')):.3f}%</b>")
    if payload.get("jupiterNetPnlPctBeforeExit") is not None:
        lines.append(f"Jupiter net pre-exit: <b>{float(payload.get('jupiterNetPnlPctBeforeExit')):.2f}%</b>")
    if peak_pnl_text != "N/A":
        lines.append(f"Peak PnL: <b>{peak_pnl_text}</b>")
    if peak_capture_text != "N/A":
        lines.append(f"Peak capture: <b>{peak_capture_text}</b>")
    if isinstance(payload.get("profitGrabMinPnlPct"), (int, float)):
        lines.append(f"Profit-grab min: <b>{float(payload['profitGrabMinPnlPct']):.1f}%</b>")
    if payload.get("consecutiveProfitableExitsBefore") is not None:
        lines.append(f"Win streak before: <b>{html.escape(str(payload.get('consecutiveProfitableExitsBefore')))}</b>")
    if payload.get("consecutiveProfitableExitsAfter") is not None:
        lines.append(f"Win streak after: <b>{html.escape(str(payload.get('consecutiveProfitableExitsAfter')))}</b>")
    if "exitIsProfitable" in payload:
        profitable = "YES" if payload.get("exitIsProfitable") is True else "NO"
        lines.append(f"Exit profitable: <b>{profitable}</b>")
    if payload.get("exitQuality"):
        lines.append(f"Exit quality: <b>{html.escape(str(payload.get('exitQuality')))}</b>")
    if payload.get("exitReview"):
        lines.append(f"Exit review: <code>{html.escape(str(payload.get('exitReview')))}</code>")
    if payload.get("exitReviewReason"):
        lines.append(f"Exit reason: <code>{html.escape(str(payload.get('exitReviewReason')))}</code>")
    return "\n".join(lines)


def _format_bridge_style_exit_message(payload: dict, phase: str) -> str:
    ca = str(_first_present(payload, "tokenAddress", "ca", "instrument") or "N/A")
    pnl_usd = _first_present(payload, "pnlUsd", "pnl_usd")
    pnl_pct = _first_present(payload, "pnlPct", "pnl_pct")
    profitable = payload.get("exitIsProfitable")
    if profitable is None:
        if isinstance(pnl_usd, (int, float)):
            profitable = float(pnl_usd) > 0
        elif isinstance(pnl_pct, (int, float)):
            profitable = float(pnl_pct) > 0
    exit_quality = str(payload.get("exitQuality") or ("GOOD_EXIT" if profitable else "BAD_EXIT" if profitable is False else "NEUTRAL_EXIT"))
    exit_review = str(payload.get("exitReview") or ("PROFITABLE_FULL_EXIT" if profitable else "NOT_PROFITABLE_EXIT" if profitable is False else "BREAKEVEN_EXIT"))
    exit_reason = str(payload.get("exitReviewReason") or ("Position closed with positive PnL." if profitable else "Exit realized negative PnL." if profitable is False else "Exit realized near break-even PnL."))
    profitable_text = "YES" if profitable is True else "NO" if profitable is False else "UNKNOWN"
    pnl_text = _paper_pnl_text(pnl_usd, pnl_pct)
    timestamp = datetime.now().strftime("%d %b %Y, %H.%M.%S WIB")
    reason = _reason_text(payload)
    mood = _exit_mood_line(profitable)
    dex_url = payload.get("dexScreenerUrl") or _dexscreener_url(ca)
    dex_line = f"DexScreener: {dex_url}" if dex_url else "DexScreener: N/A"
    return "\n".join([
        _exit_header(phase),
        "━━━━━━━━━━━━━━━━━━━━",
        f"🏷️ CA / Token: {ca}",
        f"🕒 Waktu: {timestamp}",
        "📡 Sumber: Bot1 v3.1 Tick Bayesian",
        f"🧾 Alasan: {reason}",
        f"🧠 Analisis: exit profitable {profitable_text} | exit quality {exit_quality} | exit review {exit_review} | exit reason {exit_reason}",
        mood,
        f"CA: {ca}",
        dex_line,
        f"Jupiter app: https://jup.ag/tokens/{ca}",
        f"Jupiter web swap: https://jup.ag/swap/SOL-{ca}",
        f"💰 Paper PnL: {pnl_text}",
        "",
        "🧪 Mode: PAPER_ONLY",
        "🔒 No real order was submitted.",
    ])


def _exit_header(phase: str) -> str:
    phase_upper = phase.upper()
    if phase_upper == "PARTIAL_TP":
        return "🟢 BOT1 | PARTIAL TP"
    if phase_upper == "STOP_LOSS":
        return "🔴 BOT1 | PAPER EXIT CLOSED"
    if phase_upper == "SOFT_EXIT":
        return "🟠 BOT1 | PAPER EXIT CLOSED"
    return "📤 BOT1 | PAPER EXIT CLOSED"


def _paper_pnl_text(pnl_usd: object, pnl_pct: object) -> str:
    usd = f"${float(pnl_usd):.4f}" if isinstance(pnl_usd, (int, float)) else "$N/A"
    pct = f"{float(pnl_pct):.4f}%" if isinstance(pnl_pct, (int, float)) else "N/A"
    return f"{usd} ({pct})"


def _reason_text(payload: dict) -> str:
    reason = payload.get("reason")
    if reason:
        return str(reason)
    reasons = payload.get("reasons")
    if isinstance(reasons, list) and reasons:
        return ", ".join(str(item) for item in reasons[:3])
    return "Signal passed deterministic paper-risk gates"


def _exit_mood_line(profitable: object) -> str:
    if profitable is True:
        return "🥳 Mood: Mantap, paper trade ini untung. Lumayan buat nambah napas."
    if profitable is False:
        return "😢 Mood: Yah, paper trade ini rugi. Kita catat supaya keputusan berikutnya lebih rapi."
    return "📝 Mood: Disiplin, paper trade ini sekitar impas. Kita catat untuk evaluasi."


def _first_present(payload: dict, *keys: str) -> Any:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def _is_exit_update(phase: str, payload: dict) -> bool:
    if payload.get("received_usd") is not None or payload.get("cost_basis_usd") is not None:
        return True
    return phase.upper() in {"PARTIAL_TP", "EXIT", "STOP_LOSS", "TIMEOUT", "SOFT_EXIT", "FORCED_CLOSE"}


def _pnl_source_label(source: object) -> str:
    source_text = str(source or "").upper()
    if "JUPITER" in source_text and "EXPECTED" in source_text:
        return "Jupiter expected outAmount"
    if "JUPITER" in source_text and "THRESHOLD" in source_text:
        return "Jupiter worst-case otherAmountThreshold"
    if "FALLBACK" in source_text:
        return "Fallback last observed price"
    if "DEXSCREENER" in source_text:
        return "DexScreener observed price"
    if source_text:
        return str(source)
    return "Legacy chart/observed price"


def format_error_message(payload: dict) -> str:
    message = payload.get("message") or payload.get("error") or payload
    return f"<b>BOT1 v3.1 ERROR</b>\n<pre>{html.escape(str(message)[:3000])}</pre>"


def _with_token_links(payload: dict) -> dict:
    ca = payload.get("tokenAddress") or payload.get("ca") or payload.get("instrument")
    url = _dexscreener_url(ca)
    if not url or payload.get("dexScreenerUrl"):
        return payload
    return {**payload, "dexScreenerUrl": url}


def _dexscreener_url(ca: object) -> str | None:
    if not _is_real_ca(ca):
        return None
    return f"https://dexscreener.com/solana/{str(ca).strip()}"


def _error_bridge_payload(payload: dict) -> dict[str, Any]:
    ca = payload.get("tokenAddress") or payload.get("ca") or payload.get("instrument")
    bridge_payload = {
        **payload,
        "phase": "ERROR",
        "reasons": payload.get("reasons") or [payload.get("reason") or "SYSTEM_ERROR"],
        "analysisText": payload.get("analysisText") or str(payload),
    }
    if _is_real_ca(ca):
        bridge_payload["ca"] = ca
        bridge_payload["tokenAddress"] = ca
        bridge_payload["instrument"] = ca
    else:
        bridge_payload.pop("ca", None)
        bridge_payload.pop("tokenAddress", None)
        bridge_payload["instrument"] = "N/A"
    return bridge_payload


def _has_real_ca(payload: dict) -> bool:
    return _is_real_ca(payload.get("tokenAddress") or payload.get("ca") or payload.get("instrument"))


def _is_real_ca(value: object) -> bool:
    if not value:
        return False
    text = str(value).strip()
    if text.upper() in {"SYSTEM", "N/A", "NONE", "NULL"}:
        return False
    return 32 <= len(text) <= 64


def _money(value: object) -> str:
    if not isinstance(value, (int, float)):
        return "N/A"
    return f"${float(value):,.0f}"


def _pct(value: object) -> str:
    if not isinstance(value, (int, float)):
        return "N/A"
    return f"{float(value):.1f}%"


def _retry_after(body: str) -> float:
    try:
        data = json.loads(body)
        retry = float((data.get("parameters") or {}).get("retry_after") or 5)
        return min(max(retry, 1.0), 60.0)
    except (TypeError, ValueError, json.JSONDecodeError):
        return 5.0


def _resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (Path.cwd() / path).resolve()


def _decode_process_error(stderr: bytes, stdout: bytes) -> str:
    text = (stderr or stdout or b"").decode("utf-8", errors="replace").strip()
    return text[:500] or "old Telegram bridge process failed"
