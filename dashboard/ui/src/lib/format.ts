// Formatters and the workflow vocabulary. Text from tickets, PRs and transcripts is untrusted: it is only ever
// rendered through Vue's text interpolation (never v-html).
import { reactive } from 'vue';
import type { Pr, Session, Ticket, Tokens } from '@/types';

export const ago = (ts?: string | null) => {
  if (!ts) return '—';
  const sec = Math.max(0, (Date.now() - Date.parse(ts)) / 1000);
  if (sec < 45) return 'just now';
  if (sec < 3600) return `${Math.round(sec / 60)} min ago`;
  if (sec < 86400) return `${Math.round(sec / 3600)} h ago`;
  return `${Math.round(sec / 86400)} d ago`;
};
export const msDur = (ms?: number | null) => {
  if (!ms || ms < 0) return '—';
  const sec = ms / 1000;
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m${sec % 60 >= 1 ? ` ${Math.round(sec % 60)}s` : ''}`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ${Math.round((sec % 3600) / 60)}m`;
  return `${Math.floor(sec / 86400)}d ${Math.round((sec % 86400) / 3600)}h`;
};
export const dur = (a?: string | null, b?: string | null) => (a ? msDur((b ? Date.parse(b) : Date.now()) - Date.parse(a)) : '—');
export const clock = (ts?: string) => (ts ? new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '');
export const clockS = (ts?: string) => (ts ? new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
export const when = (ts?: string | null) => (ts ? new Date(ts).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—');
export const day = (ts?: string) => (ts ? new Date(ts).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) : '');
export const num = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}k` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(Math.round(n || 0)));
export const usd = (n?: number | null) => (n == null ? '—' : n >= 100 ? `$${Math.round(n)}` : `$${n.toFixed(2)}`);
export const plural = (n: number, w: string, many = `${w}s`) => `${n} ${n === 1 ? w : many}`;
export const tokensTotal = (t?: Tokens) => (t ? t.input + t.output + t.cacheRead + t.cacheWrite : 0);
export const shortPath = (p?: string | null) => (p ? String(p).replace(/^\/Users\/[^/]+/, '~') : '');

// The tracker and target branches come from ~/.claude/slipway.json through /api/session (the session store calls setConfig)
export const conf = reactive({
  tracker: { type: 'jira', project: 'PROJ', site: null as string | null, repo: null as string | null },
  targets: ['main'],
  mergeTarget: 'main',
});
export function setConfig(s: Session) {
  if (s.tracker) Object.assign(conf.tracker, s.tracker);
  if (s.targets?.length) conf.targets = s.targets;
  if (s.mergeTarget) conf.mergeTarget = s.mergeTarget;
}
export const trackerName = () => (conf.tracker.type === 'github' ? 'GitHub Issues' : 'Jira');
export const keyOk = (k: string) => new RegExp(`^${conf.tracker.project}-\\d+$`).test(k || '');
// links are kept only for GitHub and the configured Jira site
export const safeUrl = (u?: string | null) => {
  const site = conf.tracker.site ? `|${conf.tracker.site.replace(/\./g, '\\.')}` : '';
  return u && new RegExp(`^https://(github\\.com${site})/`).test(u) ? u : null;
};
export function ticketUrl(k: string): string | null {
  const m = String(k || '').match(/^([A-Z][A-Z0-9]{1,9})-(\d+)$/);
  if (!m || m[1] !== conf.tracker.project) return null;
  if (conf.tracker.type === 'github') return conf.tracker.repo ? `https://github.com/${conf.tracker.repo}/issues/${m[2]}` : null;
  return conf.tracker.site ? `https://${conf.tracker.site}/browse/${encodeURIComponent(k)}` : null;
}

export interface Stage { key: string; label: string; desc: string; gate?: string; gateLabel?: string }
export const STAGES: Stage[] = [
  { key: 'intake', label: 'Intake', desc: 'Reads the ticket, comments, links and the code' },
  { key: 'refine', label: 'Intent', desc: 'What the change must do', gate: 'ticket', gateLabel: 'Gate 1' },
  { key: 'plan', label: 'Plan', desc: 'Steps, tests and risks', gate: 'plan', gateLabel: 'Gate 2' },
  { key: 'implement', label: 'Build', desc: 'Agents write the code test-first' },
  { key: 'review', label: 'Review', desc: 'Independent automated review rounds' },
  { key: 'pr', label: 'PRs', desc: 'One pull request per target branch' },
  { key: 'in-review', label: 'Team review', desc: 'A teammate reviews the pull request' },
  { key: 'merged', label: 'Merged', desc: 'Merged into the merge target' },
];
export const stageLabel = (k?: string) => STAGES.find((x) => x.key === k)?.label || k || '—';
export const stageIndex = (t: Ticket) => {
  const idx = STAGES.findIndex((x) => x.key === t.stage);
  return idx >= 0 ? idx : (t.stages || []).reduce((n, st, i) => (st.startedAt ? i : n), 0);
};

const ROLE: Record<string, string> = {
  coordinator: 'Coordinator', implementer: 'Implementer', fixer: 'Fixer', 'code-review': '/code-review', 'security-review': '/security-review',
  'slipway-reviewer': 'Reviewer', 'slipway-verifier': 'Verifier', Explore: 'Explorer', 'general-purpose': 'Helper',
};
export const ROLE_DESC: Record<string, string> = {
  coordinator: 'The /slipway session that runs the stages', implementer: 'Writes the code in the worktree', 'code-review': 'Claude Code\'s bundled bug review',
  'security-review': 'Claude Code\'s bundled security review', 'slipway-reviewer': 'Repo rules, security, tests', 'slipway-verifier': 'Plan and acceptance criteria',
};
export const roleName = (r?: string) => String(r || 'agent').split(' › ').map((p) => ROLE[p] || p).join(' › ');
export const AGENT_STATUS: Record<string, string> = { running: 'Running', paused: 'Paused', done: 'Done', failed: 'Failed', stopped: 'Stopped', idle: 'Idle' };

// What the owner of the next step is, as one short line.
export const OWNER_LABEL: Record<string, string> = { you: 'Your move', blocked: 'Blocked', others: 'Waiting on the team', agents: 'Agents working', done: 'Done' };

// PrimeVue Tag severities ('primary' = the Tag's default, no severity)
export type Sev = 'primary' | 'secondary' | 'success' | 'info' | 'warn' | 'danger' | 'contrast';
export const tagSev = (s?: Sev | string | null) => (!s || s === 'primary' ? undefined : s);

export const kindOf = (t: Ticket) => t.kind || ({ fix: 'fix', bug: 'fix', feature: 'feat', story: 'feat' } as Record<string, string>)[String(t.type || '').toLowerCase()] || null;
const KIND_SEVERITY: Record<string, Sev> = { fix: 'danger', feat: 'primary' };
// the one label that tells tickets apart: sandbox, or the fix/feat kind, each with its own colour
export const kindTag = (t: Ticket): { label: string; severity: Sev } | null => {
  if (t.sandbox) return { label: 'Sandbox', severity: 'info' };
  const k = kindOf(t);
  return k ? { label: k, severity: KIND_SEVERITY[k] || 'secondary' } : null;
};

export function prState(p: Pr): { sev: Sev; text: string } {
  if (p.loading) return { sev: 'secondary', text: 'Loading…' };
  if (p.error) return { sev: 'secondary', text: 'Unreadable' };
  if (p.state === 'MERGED') return { sev: 'success', text: 'Merged' };
  if (p.state === 'CLOSED') return { sev: 'danger', text: 'Closed' };
  if (p.mergeable === 'CONFLICTING') return { sev: 'danger', text: 'Conflicts' };
  if (p.checks?.failed) return { sev: 'danger', text: 'Checks failing' };
  if (p.reviewDecision === 'CHANGES_REQUESTED') return { sev: 'warn', text: 'Changes requested' };
  if (p.openThreads) return { sev: 'warn', text: 'Open threads' };
  if (p.checks?.pending) return { sev: 'info', text: 'Checks running' };
  if (p.reviewDecision === 'APPROVED') return { sev: 'success', text: 'Approved' };
  if (p.reviewDecision === 'REVIEW_REQUIRED') return { sev: 'secondary', text: 'Awaiting review' };
  return { sev: 'success', text: 'Green' };
}
const targetOrder = (base: string) => { const i = conf.targets.indexOf(base); return i < 0 ? conf.targets.length : i; };
export const byTarget = (a: Pr, b: Pr) => targetOrder(a.base) - targetOrder(b.base);
export const allPrs = (t: Ticket): Pr[] => Object.entries(t.work || {}).flatMap(([repo, w]) => (w.prs || []).map((p) => ({ ...p, repo }))).sort(byTarget);

// "opus[1m]" → "opus · 1M";  "model[context=1m,reasoning_effort=medium]" → { base, tags: ['1M', 'medium'] }
export function modelMeta(id?: string | null) {
  const m = String(id || '').match(/^([^[]+)\[(.+)\]$/);
  const base = m ? m[1] : String(id || '');
  const tags: string[] = [];
  if (m) {
    for (const p of m[2].split(',')) {
      const [k, v] = p.split('=');
      if (!v) tags.push(k.toUpperCase() === '1M' ? '1M' : k);
      else if (!(k === 'fast' && v === 'false')) tags.push(v.toUpperCase() === '1M' ? '1M' : v);
    }
  } else if (/-fast$/.test(base)) tags.push('fast');
  return { id: String(id || ''), base, tags };
}
export const shortModel = (id?: string | null) => {
  if (!id) return '—';
  const { base, tags } = modelMeta(id);
  return tags.length ? `${base} · ${tags.join(' · ')}` : base;
};

// metrics.json (slipway-metrics.sh): hours as "6.7 h" or "2.1 d"
export const hours = (h?: number | null) => (h == null ? '—' : h >= 48 ? `${(h / 24).toFixed(1)} d` : `${h} h`);

export const blockedText = (b: Ticket['blocked']) => (!b ? '' : typeof b === 'string' ? b : b.reason || '');
