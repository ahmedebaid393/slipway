// attention.mjs: turns one ticket's state into "what needs whom", so nobody has to poll the terminal.
// Pure functions over the ticket object collect.mjs builds; no I/O.
//
// Each item: { level, title, detail, command?, run?, url?, agentId?, at? }
// run: the slipway-ui button that does what `command` does in a terminal ('' = Continue, or a sub-command such as
// 'fix-review', 'merge', 'watch'). command stays for anyone working from Claude Code.
//   level: 'you'     the user has to act (answer, approve, fix, merge)
//          'blocked' nothing moves until someone removes the cause
//          'warn'    something went wrong or looks off; may need the user
//          'others'  waiting on a teammate or on CI, nothing for the user to do
//          'done'    finished
// The ticket's headline is the most urgent item, or a plain sentence for its stage.

export const LEVEL_ORDER = ['blocked', 'you', 'warn', 'others', 'done'];
const RECENT_GUARD_MS = 24 * 3600e3;
const PENDING_TOOL_MS = 120e3;

const STAGE_SENTENCE = {
  intake: ['agents', 'Reading the ticket, its comments, linked work and the code it touches.'],
  refine: ['you', 'Drafting the intent. It needs your approval (gate 1) before planning starts.'],
  plan: ['you', 'Writing the implementation plan. It needs your approval (gate 2) before any code is written.'],
  implement: ['agents', 'Agents are writing the code test-first in their own worktree.'],
  review: ['agents', 'Independent review passes are checking the change; blocking findings go back to the implementer.'],
  pr: ['agents', 'Opening the pull requests to the target branches.'],
  'in-review': ['others', 'Pull requests are open and waiting for review.'],
  merged: ['done', 'Merged. Any deployment after it, and Done, stay with you.'],
  blocked: ['blocked', 'Blocked.'],
};

// t.mergeTarget: the branch slipway merges into (the last of branches.targets); t.requireApproval: merge.requireApproval
function prItems(t) {
  const items = [];
  const mt = t.mergeTarget || 'main';
  const needApproval = t.requireApproval !== false;
  const watching = !!t.watch?.cron; // a watch (slipway-ui or a Claude Code cron) already handles checks and conflicts
  const threads = { fresh: [], answered: [] }; // one item per kind for the whole ticket: fix-review handles every PR at once
  for (const [repo, w] of Object.entries(t.work || {})) {
    for (const p of w.prs || []) {
      if (!p.state || p.loading || p.error) continue;
      const name = `PR #${p.number} (${repo} → ${p.base})`;
      if (p.state === 'MERGED') { if (p.base === mt) items.push({ level: 'done', title: `${name} is merged`, url: p.url }); continue; }
      if (p.state === 'CLOSED') { items.push({ level: 'warn', title: `${name} was closed without merging`, url: p.url }); continue; }
      const c = p.checks || { failed: 0, pending: 0, failing: [] };
      if (c.failed) {
        items.push({
          level: 'warn', title: `${c.failed} check${c.failed > 1 ? 's' : ''} failing on ${name}`, detail: c.failing.join(', '), url: p.url,
          command: p.base === mt && !watching ? `/slipway ${t.key} watch` : null, run: p.base === mt && !watching ? 'watch' : undefined,
          hint: p.base !== mt ? 'Look at the check on GitHub; it may be a known flaky or quality-gate check.' : watching ? 'The PR watch handles it on its next tick.' : `The PR watch fixes failing checks on the PR to ${mt} automatically.`,
        });
      }
      if (p.mergeable === 'CONFLICTING') {
        items.push(p.base === mt
          ? { level: 'warn', title: `${name} conflicts with ${mt}`, url: p.url, command: watching ? null : `/slipway ${t.key} watch`, run: watching ? undefined : 'watch', hint: watching ? `The PR watch merges ${mt} into the branch on its next tick (never a rebase).` : `The PR watch merges ${mt} into the branch and resolves it (never a rebase).` }
          : { level: 'you', title: `${name} conflicts with ${p.base}`, url: p.url, hint: `The agents never merge ${p.base} into the ticket branch. Resolve it on GitHub as you do today.` });
      }
      const answered = p.answeredThreads || 0;
      if (p.openThreads - answered > 0) threads.fresh.push({ n: p.openThreads - answered, p });
      if (answered > 0) threads.answered.push({ n: answered, p });
      if (p.reviewDecision === 'CHANGES_REQUESTED') {
        items.push({ level: 'you', title: `Changes requested on ${name}`, url: p.url, command: `/slipway ${t.key} fix-review`, run: 'fix-review' });
      }
      if (p.base === mt) {
        const green = !c.failed && !c.pending;
        const approved = needApproval ? p.reviewDecision === 'APPROVED' : p.reviewDecision !== 'CHANGES_REQUESTED';
        if (approved && green && !p.openThreads && p.mergeable === 'MERGEABLE') {
          const others = (w.prs || []).filter((x) => x.base !== mt && x.state === 'OPEN').map((x) => x.base);
          items.push({ level: 'you', title: `${name} is ${needApproval ? 'approved and ' : ''}green: ready to merge`, url: p.url, command: `/slipway ${t.key} merge`, run: 'merge', ...(others.length ? { hint: `Merge the PRs to ${others.join(', ')} first.` } : {}) });
        } else if (needApproval && (p.reviewDecision === 'REVIEW_REQUIRED' || !p.reviewDecision)) {
          items.push({ level: 'others', title: `Waiting for a teammate to review ${name}`, url: p.url });
        }
        if (c.pending) items.push({ level: 'others', title: `${c.pending} check${c.pending > 1 ? 's' : ''} still running on ${name}`, url: p.url });
      }
    }
  }
  const count = (list) => list.reduce((s, x) => s + x.n, 0);
  const on = (list) => list.map((x) => `#${x.p.number}`).join(', ');
  if (threads.fresh.length) {
    const n = count(threads.fresh);
    items.push({ level: 'you', title: `${n} new review thread${n > 1 ? 's' : ''} on ${on(threads.fresh)}`, url: threads.fresh[0].p.url, command: `/slipway ${t.key} fix-review`, run: 'fix-review', hint: 'The agent fixes or answers each thread; you resolve them.' });
  }
  if (threads.answered.length) {
    const n = count(threads.answered);
    items.push({ level: 'you', title: `${n} review thread${n > 1 ? 's' : ''} answered by the agent on ${on(threads.answered)}: resolve ${n > 1 ? 'them' : 'it'} on GitHub`, url: threads.answered[0].p.url, hint: 'Read the agent\'s reply (fixed, or declined with a reason). Agree: resolve the thread. Disagree: reply on GitHub, and it comes back here to fix.' });
  }
  return items;
}

function agentItems(t, now) {
  const items = [];
  const slipwayUiSession = t.control?.run?.sessionId; // its questions are answer cards (controlItems), not chat prompts
  for (const a of t.agents || []) {
    if (a.runtime === 'cursor') continue; // Cursor runs are headless; their questions come from controlItems, never Claude Code
    if (slipwayUiSession && a.sessionId === slipwayUiSession) continue;
    if (a.waiting?.kind === 'question') {
      items.push({ level: 'you', title: `Claude is asking you: ${a.waiting.text}`, detail: 'Answer it in Claude Code.', agentId: a.id, at: a.waiting.since });
    } else if (a.waiting?.kind === 'plan') {
      items.push({ level: 'you', title: 'Claude is waiting for you to approve a plan', detail: 'Answer it in Claude Code.', agentId: a.id, at: a.waiting.since });
    } else if (a.waiting?.kind === 'tool' && a.kind === 'coordinator' && now - Date.parse(a.waiting.since) > PENDING_TOOL_MS) {
      items.push({ level: 'warn', title: `The coordinator has waited ${Math.round((now - Date.parse(a.waiting.since)) / 60e3)} min on: ${a.waiting.text}`, detail: 'Either a long command, or a permission prompt waiting for you in Claude Code.', agentId: a.id, at: a.waiting.since });
    }
  }
  // the latest run of each headless role: did it end badly?
  const latest = new Map();
  for (const a of t.agents || []) if (a.kind === 'headless' && (!latest.has(a.role) || String(a.startedAt) > String(latest.get(a.role).startedAt))) latest.set(a.role, a);
  for (const a of latest.values()) {
    if (a.status === 'failed') items.push({ level: 'warn', title: `The last ${a.role} run failed`, detail: a.result?.text?.split('\n')[0]?.slice(0, 200), agentId: a.id, at: a.lastAt, command: `/slipway ${t.key}`, run: '' });
    else if (a.status === 'stopped' && !['in-review', 'merged'].includes(t.stage)) items.push({ level: 'warn', title: `The last ${a.role} run stopped without a result`, detail: 'It may have been interrupted (kill switch, closed session, crash).', agentId: a.id, at: a.lastAt, command: `/slipway ${t.key}`, run: '' });
  }
  return items;
}

// Gates reviewed in slipway-ui: waiting for you, or decided and waiting for the workflow to continue.
const GATE_NAME = { ticket: ['Gate 1', 'intent'], plan: ['Gate 2', 'plan'] };
function reviewItems(t) {
  const items = []; const handles = {};
  for (const [gate, g] of Object.entries(t.review?.gates || {})) {
    const [label, name] = GATE_NAME[gate] || [gate, gate];
    const docs = (t.review.docs || []).filter((d) => d.gate === gate);
    if (!docs.length) continue;
    const open = docs.reduce((n, d) => n + (t.review.open?.[d.doc] || 0), 0);
    const review = { doc: docs[0].doc };
    if (g.waiting) {
      handles[gate] = true;
      items.push({ level: 'you', title: `The ${name} is ready for your review (${label})`, detail: `${docs.map((d) => d.label).join(' + ')}${open ? ` · ${open} open comment${open > 1 ? 's' : ''}` : ''}`, review, at: g.pendingAt });
    } else if (g.decidedSinceWaiting && t.control?.run?.status === 'running') {
      handles[gate] = true;
      items.push({ level: 'others', title: `Continuing: the workflow is applying your ${label} decision`, review, at: g.decision.at });
    } else if (g.decidedSinceWaiting && t.control) {
      handles[gate] = true;
      items.push({ level: 'you', title: `Your ${label} decision is recorded, but the workflow didn't continue`, hint: t.control.stopped ? 'The ticket is stopped: press Resume.' : 'Press Continue on the ticket page.', review, control: 'continue', at: g.decision.at });
    } else if (g.decidedSinceWaiting) {
      handles[gate] = true;
      const d = g.decision.decision;
      const title = d === 'approve' ? `${label} approved: continue the workflow so it moves on`
        : d === 'changes' ? `Changes requested on the ${name}: continue the workflow so the agent revises it`
          : `You stopped the ticket at ${label}: continue once so the workflow records it`;
      items.push({ level: 'you', title, command: `/slipway ${t.key}`, run: '', hint: 'Press Continue (or run it in Claude Code).', review, at: g.decision.at });
    }
  }
  return { items, handles };
}

// What slipway-ui's own runs need: answers to questions and permission requests, a stopped ticket, a failed run.
function controlItems(t) {
  const c = t.control; const items = [];
  if (!c) return items;
  if (c.stopped) items.push({ level: 'blocked', title: 'Stopped in slipway-ui', hint: 'Its agents are denied every action. Press Resume on the ticket page to continue.', control: 'resume' });
  const who = c.run?.runtime === 'cursor' ? 'Cursor' : 'Claude';
  for (const p of c.run?.pending || []) {
    items.push({
      level: 'you', pending: p, at: p.at,
      title: p.kind === 'question' ? `${who} is asking you: ${p.questions.map((q) => q.question).join(' · ')}`
        : p.kind === 'plan' ? `${who} wants your OK on a plan before going on` : `${who} asks to run: ${p.verb} ${p.summary}`.trim(),
    });
  }
  if (c.run && ['failed'].includes(c.run.status)) items.push({ level: 'warn', title: 'The last slipway-ui run failed', detail: c.run.error || c.run.result?.split('\n')[0], control: 'continue', at: c.run.endedAt });
  return items;
}

export function ticketAttention(t, { stop = false, now = Date.now() } = {}) {
  const items = [...controlItems(t)];
  if (stop) items.push({ level: 'blocked', title: 'The emergency brake is on: every agent on this machine is stopped', command: 'rm ~/.slipway/STOP', hint: 'Remove the file in a terminal to continue. slipway-ui has no button for it on purpose.' });
  if (t.finished && t.sandbox) items.push({ level: 'done', title: 'Sandbox finished: it ended after gate 2, before any worktree, commit or tracker step', hint: 'To try again: dashboard/test/make-sandbox.sh <n> builds a fresh one.' });
  else if (t.blocked) {
    const b = typeof t.blocked === 'string' ? t.blocked : `${t.blocked.stage ? `${t.blocked.stage}${t.blocked.repo ? ` (${t.blocked.repo})` : ''}: ` : ''}${t.blocked.reason || JSON.stringify(t.blocked)}`;
    items.push({ level: 'blocked', title: `Blocked: ${b}`, ...(t.sandbox ? {} : { control: 'unblock' }), command: `/slipway ${t.key} status`, hint: t.sandbox ? 'Sandbox ticket.' : (/round limit:/.test(b) ? 'The agents used up their rounds for this kind of fix (3 each). Press Allow one more round & continue to go on, or revisit the plan: the same problem again usually means the design is wrong.' : 'Fix the cause, then press Unblock & continue.') });
  }
  items.push(...agentItems(t, now));
  const running = (t.agents || []).some((a) => a.status === 'running');
  const viaUi = reviewItems(t);
  items.push(...viaUi.items);
  if (!running && !viaUi.handles.ticket && t.stage === 'refine' && !t.gates?.ticket) items.push({ level: 'you', title: 'The intent is waiting for your approval (gate 1)', command: `/slipway ${t.key}`, run: '', hint: 'Continue asks for it on the Review page.' });
  if (!running && !viaUi.handles.plan && t.stage === 'plan' && !t.gates?.plan) items.push({ level: 'you', title: 'The plan is waiting for your approval (gate 2)', command: `/slipway ${t.key}`, run: '', hint: 'Continue asks for it on the Review page.' });
  items.push(...prItems(t));
  const denied = (t.guard || []).filter((g) => g.decision === 'deny' && now - Date.parse(g.ts) < RECENT_GUARD_MS);
  if (denied.length) items.push({ level: 'warn', title: `The guard blocked ${denied.length} action${denied.length > 1 ? 's' : ''} in the last 24 h`, detail: denied.at(-1).reason, at: denied.at(-1).ts });
  for (const [repo, w] of Object.entries(t.work || {})) {
    const n = w.git?.uncommitted?.length;
    if (n && !running) items.push({ level: 'warn', title: `${n} uncommitted file${n > 1 ? 's' : ''} in the ${repo} worktree and no agent is running`, detail: w.git.uncommitted.slice(0, 5).map((f) => f.file).join(', ') });
  }
  items.sort((a, b) => LEVEL_ORDER.indexOf(a.level) - LEVEL_ORDER.indexOf(b.level));
  return items;
}

// One sentence for the ticket and who owes the next step: you, others, agents, blocked or done.
export function headline(t, items) {
  const running = (t.agents || []).filter((a) => a.status === 'running');
  const top = items.find((i) => i.level === 'blocked' || i.level === 'you');
  if (!top && t.control?.run?.status === 'running') return { owner: 'agents', text: `slipway-ui is running ${t.control.run.prompt}.` };
  if (top) return { owner: top.level === 'blocked' ? 'blocked' : 'you', text: top.title };
  if (t.finished) return { owner: 'done', text: t.sandbox ? 'Sandbox finished: it ended after gate 2.' : 'Merged. Any deployment after it, and Done, are yours.' };
  if (running.length) return { owner: 'agents', text: `${running.length} agent${running.length > 1 ? 's are' : ' is'} working: ${running.map((a) => a.role).join(', ')}.` };
  const [owner, text] = STAGE_SENTENCE[t.stage] || ['agents', t.stage || 'Not started.'];
  const others = items.find((i) => i.level === 'others');
  if (t.stage === 'in-review' && others) return { owner: 'others', text: others.title };
  return { owner, text };
}
