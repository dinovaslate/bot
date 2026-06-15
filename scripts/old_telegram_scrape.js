'use strict';

const path = require('node:path');

const SOLANA_CA_PATTERN = /\b[1-9A-HJ-NP-Za-km-z]{32,44}\b/g;

function resolveOldRepo() {
  return path.resolve(process.env.OBSIDIAN_REPO_PATH || path.join(__dirname, '..', '..', 'obsidian-oversight-transfer-20260607-124012'));
}

function normalizeUsername(value) {
  return String(value || '').trim().replace(/^@/, '').toLowerCase();
}

function extractTokenCas(post) {
  const result = [];
  const links = Array.isArray(post.links) ? post.links : [];
  for (const link of links) {
    if (!isTokenLink(link)) continue;
    for (const ca of String(link).match(SOLANA_CA_PATTERN) || []) {
      if (!result.includes(ca)) result.push(ca);
    }
  }
  if (!result.length) {
    for (const ca of String(post.text || '').match(SOLANA_CA_PATTERN) || []) {
      if (!result.includes(ca)) result.push(ca);
    }
  }
  return result;
}

function isTokenLink(value) {
  const link = String(value || '');
  const lower = link.toLowerCase();
  if (lower.includes('/account/') || lower.includes('/wallet/') || lower.includes('/holder')) return false;
  return lower.includes('/token/') || lower.includes('dexscreener.com') || /https?:\/\/t\.me\/[1-9A-HJ-NP-Za-km-z]{32,44}/.test(link);
}

async function main() {
  const usernames = process.argv.slice(2).map(normalizeUsername).filter(Boolean);
  if (!usernames.length) throw new Error('No Telegram channel usernames were provided.');

  const oldRepo = resolveOldRepo();
  const { TelegramPublicPreviewConnector } = require(path.join(oldRepo, 'src', 'connectors', 'telegram-public-preview.js'));
  const timeoutMs = Number(process.env.TELEGRAM_BRIDGE_TIMEOUT_MS || 20000);
  const posts = [];

  for (const username of usernames) {
    const connector = new TelegramPublicPreviewConnector({ channelUsername: username, timeoutMs });
    const recent = await connector.getRecentPosts();
    for (const post of recent) {
      posts.push({
        message_id: post.messageId,
        messageId: post.messageId,
        timestamp: post.date,
        date: post.date,
        text: post.text || '',
        links: Array.isArray(post.links) ? post.links : [],
        token_cas: extractTokenCas(post),
        channelUsername: post.channelUsername || username,
        transport: post.transport || 'OLD_PUBLIC_WEB_PREVIEW',
      });
    }
  }

  process.stdout.write(`${JSON.stringify({ ok: true, posts })}\n`);
}

main().catch((error) => {
  process.stderr.write(`${JSON.stringify({ ok: false, error: error.message })}\n`);
  process.exitCode = 1;
});
