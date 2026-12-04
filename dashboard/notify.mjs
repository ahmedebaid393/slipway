// Mac notifications when something new needs you (a gate to review, a question card, approved and ready to merge,
// a stopped or blocked ticket). The first pass after slipway-ui starts only takes stock, so a restart doesn't replay
// everything. Each item notifies once; it notifies again only after it went away and came back.
import { execFile } from 'node:child_process';

const LEVELS = new Set(['you', 'blocked']);
const MAX_PER_PASS = 3;

export function itemsNeedingYou(tickets) {
  return tickets.flatMap((t) => (t.attention || []).filter((i) => LEVELS.has(i.level)).map((i) => ({ key: t.key, title: i.title, id: `${t.key}|${i.title}` })));
}

// prev: the Set of ids seen last pass, or null on the first pass. Returns the new set and what to notify.
export function diff(prev, tickets) {
  const items = itemsNeedingYou(tickets);
  const ids = new Set(items.map((i) => i.id));
  if (!prev) return { ids, fresh: [] };
  return { ids, fresh: items.filter((i) => !prev.has(i.id)) };
}

// Notification lines for one pass: at most MAX_PER_PASS, then a summary line.
export function lines(fresh) {
  const out = fresh.slice(0, MAX_PER_PASS).map((i) => ({ title: `slipway-ui · ${i.key}`, text: i.title }));
  if (fresh.length > MAX_PER_PASS) out.push({ title: 'slipway-ui', text: `and ${fresh.length - MAX_PER_PASS} more things need you` });
  return out;
}

// The text goes in as arguments, never into the AppleScript source.
export function show({ title, text }) {
  execFile('/usr/bin/osascript', ['-e', 'on run argv', '-e', 'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"', '-e', 'end run',
    String(title).slice(0, 80), String(text).slice(0, 180)], { timeout: 5000 }, () => {});
}
