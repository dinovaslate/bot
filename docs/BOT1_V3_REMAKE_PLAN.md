# Bot 1 v3.1 Telegram-only remake plan

Decision from latest user instruction: build in a new folder from scratch because the strategy changed substantially.

Preserved compatibility boundary:
- Existing Node.js Telegram broadcaster is not modified.
- New Python broadcaster exposes a clean adapter that can wrap any existing broadcaster object if one is injected.
- Telegram Bot API direct sending is the default standalone fallback.

Removed:
- Discord webhook config.
- DISCORD_WEBHOOK_URL requirement.
- Discord alert manager.

New modules:
- Tick data ingestion via Helius WebSocket and HTTP fallback.
- Telegram call polling fallback.
- DexScreener and GoPlus fetchers.
- 30-second order-flow buffer.
- Honeypot/fake-pump pattern detector.
- Bayesian momentum scorer.
- Confluence and entry state machine.
- Paper trader and SQLite ledger.
- Telegram-only alert routing for startup, connection health, candidate decisions, paper entries/exits, daily summary, and errors.
