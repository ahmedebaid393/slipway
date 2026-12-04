// keys.mjs: the ticket-key rules, from `tracker` in ~/.claude/slipway.json (Jira project, default PROJ; GH for GitHub
// Issues). One place for the dashboard. The same rule lives in skills/slipway/scripts/slipway-key.sh and
// hooks/slipway-guard.py; keep the three in step. SBX = made-up rehearsal tickets, never in the tracker.
import { config } from './config.mjs';

export const PROJECT = config().tracker.project;
export const KEY_SRC = `(?:${PROJECT}|SBX)-\\d+`; // any ticket, for use inside a bigger regex
export const KEY_RE = new RegExp(`^${KEY_SRC}$`);
export const TICKET_RE = new RegExp(`^${PROJECT}-\\d+$`);
export const KEY_ANY = new RegExp(`\\b${KEY_SRC}\\b`, 'g'); // every key in a text
