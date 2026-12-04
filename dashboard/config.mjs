// config.mjs: ~/.claude/slipway.json (written by install.sh), read fresh on each call and normalized. The same model
// as skills/slipway/scripts/slipway-config.sh and hooks/slipway-guard.py; keep the three in step.
import fs from 'node:fs';
import path from 'node:path';

const REPO_NAME = /^[a-z0-9][a-z0-9._-]{0,39}$/;
const JIRA_PROJECT = /^[A-Z][A-Z0-9]{1,9}$/;

const home = () => process.env.HOME;
const abs = (p) => (typeof p !== 'string' || !p ? null : p === '~' ? home() : p.startsWith('~/') ? path.join(home(), p.slice(2)) : p);
const obj = (v) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});

export function rawConfig() {
  try { return obj(JSON.parse(fs.readFileSync(path.join(home(), '.claude/slipway.json'), 'utf8'))); } catch { return {}; }
}

// repos: [{name, path, profile}], or the short form {"<name>": "<path>"}
function repos(c) {
  const list = Array.isArray(c.repos) ? c.repos : Object.entries(obj(c.repos)).map(([name, p]) => ({ name, path: p }));
  return list.filter((r) => r && REPO_NAME.test(r.name) && typeof r.path === 'string')
    .map((r) => ({ name: r.name, path: abs(r.path), profile: abs(r.profile) }));
}

function tracker(c) {
  const t = obj(c.tracker);
  if (t.type === 'github') {
    const repo = typeof obj(t.github).repo === 'string' && /^[\w.-]+\/[\w.-]+$/.test(t.github.repo) ? t.github.repo : null;
    return { type: 'github', project: 'GH', repo, site: null };
  }
  const j = obj(t.jira);
  return {
    type: 'jira',
    project: JIRA_PROJECT.test(j.project) ? j.project : 'PROJ',
    site: typeof j.site === 'string' && /^[a-z0-9.-]+$/i.test(j.site) ? j.site.toLowerCase() : null,
    repo: null,
  };
}

export function config() {
  const c = rawConfig();
  const targets = (Array.isArray(obj(c.branches).targets) ? c.branches.targets : []).filter((b) => typeof b === 'string' && b);
  if (!targets.length) targets.push('main');
  return {
    ghUser: typeof c.ghUser === 'string' ? c.ghUser : null,
    repos: repos(c),
    worktrees: abs(c.worktrees) || path.join(home(), 'slipway-wt'),
    targets,
    mergeTarget: targets.at(-1),
    requireApproval: obj(c.merge).requireApproval !== false,
    tracker: tracker(c),
  };
}

export const repoPath = (name, cfg = config()) => cfg.repos.find((r) => r.name === name)?.path || null;

// The page of a ticket in the tracker, or null (sandbox tickets, no site or repo configured)
export function ticketUrl(key, cfg = config()) {
  const m = String(key || '').match(/^([A-Z][A-Z0-9]{1,9})-(\d+)$/);
  if (!m || m[1] !== cfg.tracker.project) return null;
  if (cfg.tracker.type === 'github') return cfg.tracker.repo ? `https://github.com/${cfg.tracker.repo}/issues/${m[2]}` : null;
  return cfg.tracker.site ? `https://${cfg.tracker.site}/browse/${key}` : null;
}
