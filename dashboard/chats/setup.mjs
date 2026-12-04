#!/usr/bin/env node
// install.sh's "chats" step: choose which agents slipway-ui lists chats from, then build the first index.
// Offers only the agents on settings/agents.json that are installed here.
//   node dashboard/chats/setup.mjs          ask only if you haven't chosen yet
//   node dashboard/chats/setup.mjs --ask    ask again (install.sh --chats)
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline/promises';
import { detected, refresh, sources } from './index.mjs';

const CFG = path.join(os.homedir(), '.claude', 'slipway.json');
const cfg = (() => { try { return JSON.parse(fs.readFileSync(CFG, 'utf8')); } catch { return null; } })();
if (!cfg) { console.log('  skipped: no ~/.claude/slipway.json yet'); process.exit(0); }

const found = detected();
const ready = found.filter((a) => a.adapter);
const later = found.filter((a) => !a.adapter);
if (!ready.length) { console.log('  no agent with chats found on this Mac'); process.exit(0); }

let chosen = cfg.chats?.sources;
const ask = process.argv.includes('--ask') || !Array.isArray(chosen);
if (ask) {
  // ask only with a terminal attached; otherwise (CI, tests, piped input) take every agent found
  const tty = process.stdin.isTTY ? (() => { try { return fs.createReadStream(null, { fd: fs.openSync('/dev/tty', 'r') }); } catch { return null; } })() : null;
  const interactive = !!tty;
  chosen = [];
  console.log('  Which agents should the Chats tab list? (Enter = yes)');
  const rl = interactive ? readline.createInterface({ input: tty, output: process.stdout }) : null;
  for (const a of ready) {
    const answer = rl ? (await rl.question(`    ${a.name}? [Y/n] `)).trim().toLowerCase() : 'y';
    if (!answer || answer.startsWith('y')) chosen.push(a.id);
  }
  rl?.close(); tty?.destroy();
  cfg.chats = { ...(cfg.chats || {}), sources: chosen };
  fs.writeFileSync(CFG, `${JSON.stringify(cfg, null, 2)}\n`);
  console.log(`  listing chats from: ${chosen.length ? ready.filter((a) => chosen.includes(a.id)).map((a) => a.name).join(', ') : 'none'}`);
} else console.log(`  kept: ${sources().map((a) => a.name).join(', ') || 'none'} (./install.sh --chats to change)`);
if (later.length) console.log(`  found but not supported yet: ${later.map((a) => a.name).join(', ')}`);

const s = await refresh();
const n = Object.values(s.groups).reduce((k, g) => k + g.items.length, 0);
console.log(`  indexed ${n} chats${Object.values(s.groups).some((g) => g.error) ? ' (some sources could not be read; slipway-ui shows which)' : ''}`);
