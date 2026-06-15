'use strict';

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

function resolveOldRepo() {
  return path.resolve(process.env.OBSIDIAN_REPO_PATH || path.join(__dirname, '..', '..', 'obsidian-oversight-transfer-20260607-124012'));
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => { data += chunk; });
    process.stdin.on('error', reject);
    process.stdin.on('end', () => resolve(data));
  });
}

function loadReviewChat(oldRepo) {
  const reviewPath = path.join(oldRepo, '.local-data', 'telegram-review-chat.json');
  if (process.env.TELEGRAM_CHAT_ID) return { chatId: process.env.TELEGRAM_CHAT_ID };
  if (!fs.existsSync(reviewPath)) return { chatId: null };
  return JSON.parse(fs.readFileSync(reviewPath, 'utf8'));
}

function asFiniteOrNull(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function asBooleanOrNull(value) {
  if (value === true || value === 'true' || value === 'YES' || value === 'yes') return true;
  if (value === false || value === 'false' || value === 'NO' || value === 'no') return false;
  return null;
}

function reasonsFrom(payload) {
  const items = [];
  for (const reason of payload.reasons || []) {
    if (reason !== null && reason !== undefined) items.push(String(reason));
  }
  if (payload.reason) items.push(String(payload.reason));
  const patterns = payload.analysis?.suspiciousPatterns || payload.suspiciousPatterns || [];
  for (const pattern of patterns) items.push(String(pattern));
  return [...new Set(items)].slice(0, 8);
}

function normalizePhase(payload) {
  const phase = String(payload.phase || payload.event || 'ALERT').toUpperCase();
  if (phase === 'ENTRY') return 'ENTRY';
  if (['EXIT', 'PARTIAL_TP', 'STOP_LOSS', 'TIMEOUT', 'TIMEOUT_EXIT', 'SOFT_EXIT', 'FORCED_CLOSE'].includes(phase)) return 'EXIT';
  if (['DECLINE', 'FAKE_PUMP', 'WHALE_PUMP'].includes(phase)) return 'DECLINE';
  return phase;
}

function analysisText(payload) {
  if (payload.analysisText) return String(payload.analysisText);
  const parts = [];
  const analysis = payload.analysis || {};
  if (payload.probability !== undefined && payload.probability !== null) {
    parts.push(`Bayesian probability ${Number(payload.probability).toFixed(3)}`);
  }
  if (payload.tier || analysis.tier) parts.push(`tier ${payload.tier || analysis.tier}`);
  if (analysis.whaleConcentrationPct !== undefined && analysis.whaleConcentrationPct !== null) {
    parts.push(`whale concentration ${Number(analysis.whaleConcentrationPct).toFixed(2)}%`);
  }
  if (analysis.uniqueBuyers !== undefined && analysis.uniqueBuyers !== null) {
    parts.push(`unique buyers ${analysis.uniqueBuyers}`);
  }
  if (analysis.txVelocityPerSec !== undefined && analysis.txVelocityPerSec !== null) {
    parts.push(`tx velocity ${Number(analysis.txVelocityPerSec).toFixed(2)}/sec`);
  }
  const exitIsProfitable = asBooleanOrNull(payload.exitIsProfitable);
  if (exitIsProfitable !== null) {
    parts.push(`exit profitable ${exitIsProfitable ? 'YES' : 'NO'}`);
  }
  if (payload.exitQuality) parts.push(`exit quality ${payload.exitQuality}`);
  if (payload.exitReview) parts.push(`exit review ${payload.exitReview}`);
  if (payload.exitReviewReason) parts.push(`exit reason ${payload.exitReviewReason}`);
  if (analysis.signalsFor?.length) parts.push(`for: ${analysis.signalsFor.slice(0, 4).join(', ')}`);
  if (analysis.signalsAgainst?.length) parts.push(`against: ${analysis.signalsAgainst.slice(0, 4).join(', ')}`);
  return parts.join(' | ') || 'Bot1 v3.1 tick-level Bayesian order-flow decision.';
}

function buildRecord(payload) {
  const ca = payload.tokenAddress || payload.ca || payload.instrument || 'N/A';
  const phase = normalizePhase(payload);
  return {
    id: crypto.randomBytes(6).toString('hex'),
    botName: 'bot1',
    phase,
    instrument: ca,
    instrumentType: 'CA',
    sourceLabel: payload.sourceLabel || payload.source || 'Bot1 v3.1 Tick Bayesian',
    source: payload.source || payload.sourceLabel || 'BOT1_V3_TICK_ENGINE',
    correlationKey: payload.correlationKey || `BOT1_V3:${phase}:${ca}:${Date.now()}`,
    tokenAddress: ca,
    timestamp: payload.timestamp || new Date().toISOString(),
    reasons: reasonsFrom(payload),
    analysis: analysisText(payload).slice(0, 360),
    entryAmountUsd: asFiniteOrNull(payload.entryAmountUsd),
    testMode: payload.testMode || null,
    paperOrderSuppressed: payload.paperOrderSuppressed === true,
    pnlUsd: asFiniteOrNull(payload.pnlUsd),
    pnlPct: asFiniteOrNull(payload.pnlPct),
    entryPriceUsd: asFiniteOrNull(payload.entryPriceUsd),
    exitPriceUsd: asFiniteOrNull(payload.exitPriceUsd),
    exitIsProfitable: asBooleanOrNull(payload.exitIsProfitable),
    exitQuality: payload.exitQuality || null,
    exitReview: payload.exitReview || null,
    exitReviewReason: payload.exitReviewReason || null,
    side: payload.side || null,
    executionEconomics: payload.executionEconomics || null,
  };
}

function fallbackText(payload) {
  const ca = payload.tokenAddress || payload.ca || payload.instrument || 'N/A';
  const phase = normalizePhase(payload);
  const reasons = reasonsFrom(payload).join(', ') || 'N/A';
  const exitIsProfitable = asBooleanOrNull(payload.exitIsProfitable);
  const lines = [
    `BOT1 | ${phase}`,
    `CA: ${ca}`,
    `Tier: ${payload.tier || payload.analysis?.tier || 'N/A'}`,
    `Probability: ${payload.probability ?? payload.analysis?.probability ?? 'N/A'}`,
    `Reason: ${reasons}`,
    analysisText(payload),
  ];
  if (exitIsProfitable !== null) lines.push(`Exit profitable: ${exitIsProfitable ? 'YES' : 'NO'}`);
  if (payload.exitQuality) lines.push(`Exit quality: ${payload.exitQuality}`);
  if (payload.exitReview) lines.push(`Exit review: ${payload.exitReview}`);
  if (payload.exitReviewReason) lines.push(`Exit reason: ${payload.exitReviewReason}`);
  lines.push(
    '',
    'Mode: PAPER_ONLY',
    'No real order was submitted.',
  );
  return [
    ...lines,
  ].join('\n');
}

function formatAcceptMessage(payload) {
  const ca = payload.tokenAddress || payload.ca || payload.instrument || 'N/A';
  const liquidity = Number(payload.liquidityUsd ?? payload.dex_liquidity ?? payload.analysis?.liquidityUsd);
  const marketCap = Number(payload.marketCapUsd ?? payload.dex_market_cap ?? payload.analysis?.marketCapUsd);
  const lines = [
    '🟡 BOT1 | ACCEPTED FOR MONITORING',
    '━━━━━━━━━━━━━━━━━━━━',
    `CA: ${ca}`,
    `Liquidity: ${Number.isFinite(liquidity) ? `$${liquidity.toLocaleString('en-US', { maximumFractionDigits: 0 })}` : 'N/A'}`,
    `Market Cap: ${Number.isFinite(marketCap) ? `$${marketCap.toLocaleString('en-US', { maximumFractionDigits: 0 })}` : 'N/A'}`,
    `Reason: ${reasonsFrom(payload).join(', ') || 'ACCEPTED_FOR_TICK_MONITORING'}`,
    payload.analysisText || 'Waiting for Helius tick-level order-flow confirmation.',
    '',
    'Mode: PAPER_ONLY / confirmation only',
    'No real order was submitted.',
  ];
  return lines.join('\n');
}

async function main() {
  const payload = JSON.parse(String(await readStdin() || '{}').replace(/^\uFEFF/, ''));
  const oldRepo = resolveOldRepo();
  const { TelegramBotConnector } = require(path.join(oldRepo, 'src', 'connectors', 'telegram.js'));
  const { formatMessage } = require(path.join(oldRepo, 'src', 'lib', 'telegram-notification-hub.js'));
  const token = process.env.TELEGRAM_BOT_TOKEN || process.env.TELEGRAM_SIGNAL1_TOKEN || process.env.BOT1_TELEGRAM_TOKEN;
  const reviewChat = loadReviewChat(oldRepo);
  if (!reviewChat.chatId) throw new Error('Telegram review chat id is missing.');

  const connector = new TelegramBotConnector({ token, timeoutMs: Number(process.env.TELEGRAM_BRIDGE_TIMEOUT_MS || 20000) });
  let text;
  try {
    text = normalizePhase(payload) === 'ACCEPT' ? formatAcceptMessage(payload) : formatMessage(buildRecord(payload));
  } catch (error) {
    text = fallbackText(payload);
  }
  if (process.env.TELEGRAM_BRIDGE_DRY_RUN === '1') {
    const outgoingText = String(text || '').slice(0, 3900);
    process.stdout.write(`${JSON.stringify({ ok: true, dryRun: true, chatId: reviewChat.chatId, text: outgoingText, textPreview: outgoingText.slice(0, 500) })}\n`);
    return;
  }
  const outgoingText = String(text || '').slice(0, 3900);
  const response = await connector.sendMessage(reviewChat.chatId, outgoingText);
  process.stdout.write(`${JSON.stringify({ ok: true, chatId: reviewChat.chatId, messageId: response.result?.message_id || null, text: outgoingText })}\n`);
}

main().catch((error) => {
  process.stderr.write(`${JSON.stringify({ ok: false, error: error.message })}\n`);
  process.exitCode = 1;
});
