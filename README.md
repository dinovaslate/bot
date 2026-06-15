# Bot 1 v3.1 Telegram-only Tick Engine

Implementasi baru terpisah untuk strategi tick-level. Tidak ada Discord, tidak ada `DISCORD_WEBHOOK_URL`, dan semua alert keluar lewat Telegram.

## Quick start

```powershell
cd C:\Users\Dinova\IdeaProjects\untitled1\bot1_v3_telegram_tick
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
python scripts\import_local_secrets.py
# edit .env.local and fill TELEGRAM_CHAT_ID
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m bot1_v3_latest.main --config config\development.yaml
```

`import_local_secrets.py` membaca `..\apikey.txt` dan `C:\Users\Dinova\Downloads\PENTING (1).txt`, lalu menulis `.env.local`. File secret itu masuk `.gitignore`.

## Backtest

```powershell
python scripts\backtest.py --config config\development.yaml --min-transactions 20
python scripts\backtest.py --config config\development.yaml --json
```

Backtest replay membaca tabel `transactions`, memutar ulang setiap CA secara kronologis melalui pipeline live yang sama, lalu mencetak TP/FP/FN/TN, win rate, FP/FN rate, PnL, peak capture, tier performance, fake-pump reasons, decline reasons, dan Bayesian calibration.

## Notification rule

`TelegramBroadcasterAdapter` adalah satu-satunya interface notifikasi:

```python
async def send_alert(message: str) -> None
async def send_decision(decision_payload: dict) -> None
async def send_trade_update(trade_payload: dict) -> None
async def send_error(error_payload: dict) -> None
```

Jika broadcaster lama tersedia sebagai object Python dengan method berbeda, adapter akan memanggil method lama tanpa rewrite. Jika tidak, adapter memakai Telegram Bot API langsung.

## Current DoD coverage

Implemented:
- Telegram call adapter and Telegram-only broadcaster adapter.
- DexScreener pair fetch and GoPlus risk check.
- Helius tick parser/manager skeleton with reconnect and HTTP fallback hook.
- 30-second rolling order-flow metrics updated on every transaction.
- WHALE_PUMP, INSIDER_DUMP, SYBIL_ATTACK, MEV_SANDWICH, WHALE_MACHINE, COORDINATED_WALLETS, and transfer-tax impact detection.
- Bayesian P(runner | data) scoring with signals for/against.
- Tier S/A/B/Decline entry logic and rescue lane.
- Paper-only entries/exits with partial TP, stop loss, soft exit, timeout, forced close.
- SQLite tables for tokens, transactions, decisions, positions, wallet clusters, daily metrics.
- Terminal dashboard and Telegram lifecycle alerts.
- Historical replay backtest and calibration report.

Still requires real environment validation:
- Confirm the Telegram bot is a member/admin of the source channels or use the existing Node scraper as injected adapter.
- Fill `TELEGRAM_CHAT_ID` in `.env.local`.
- Run live Helius payload validation against actual swap notifications; parsers often need adjustment per Helius subscription format.
- Backtest quality depends on having real historical transaction rows and outcome labels.

## Scope safety

Bot ini paper-only. Tidak ada private key dan tidak ada real order execution. Profit, FN/FP target, dan rug avoidance adalah target evaluasi, bukan jaminan.
