// API, WebSocket, diff, policy, review document, and chat shapes from Slipway's FastAPI server.

import type { Overview, ReviewGate } from './domain';

export type TelemetryMessage =
  | { type: 'overview'; data: Overview; ts?: string }
  | { type: 'ping'; ts?: string }
  | { type: 'pong'; ts?: string };

export interface DiffLine {
  type: 'add' | 'del' | 'context' | string;
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

export interface DiffHunk {
  header: string;
  oldStart: number;
  oldLines: number;
  newStart: number;
  newLines: number;
  lines: DiffLine[];
}

export interface DiffFile {
  path: string;
  oldPath?: string | null;
  status: 'added' | 'modified' | 'deleted' | 'renamed' | 'copied' | 'untracked' | string;
  additions: number;
  deletions: number;
  binary: boolean;
  language?: string | null;
  hunks: DiffHunk[];
}

export interface DiffResponse {
  key: string;
  repo: string;
  mode: 'branch' | 'uncommitted';
  base?: string | null;
  branch?: string | null;
  riskTier?: 'Automated' | 'Attested' | 'Reviewed' | string | null;
  riskSummary?: string | null;
  stats: { files: number; additions: number; deletions: number };
  truncated: boolean;
  files: DiffFile[];
  error?: string | null;
}

export interface PolicyGuardEvent {
  ts?: string;
  ticket?: string;
  decision: 'deny' | 'ask' | string;
  reason: string;
  tool?: string;
  input?: string;
}

export interface PolicyStatus {
  globalStop: boolean;
  sandboxEnabled: boolean;
  failClosed: boolean;
  allowUnsandboxed: boolean;
  allowedDomains: string[];
  protectedPaths: string[];
  guardSummary: {
    total: number;
    denied: number;
    asked: number;
    recent: PolicyGuardEvent[];
  };
}

export interface AgentEvent {
  i: number;
  ts?: string;
  kind: 'tool' | 'say' | 'prompt' | 'system';
  name?: string;
  verb?: string;
  summary?: string;
  text?: string;
  detail?: string;
  result?: { text?: string; isError?: boolean } | null;
}

export interface Comment {
  id: string;
  kind: 'change' | 'question' | 'suggestion';
  status: 'open' | 'addressed' | 'declined';
  text: string;
  by: string;
  at: string;
  v: number;
  editedAt?: string;
  at_block?: string | null;
  anchor?: 'outdated' | 'general' | string;
  quote?: string;
  attachments?: string[];
  reply?: { text?: string; at?: string; v?: number } | null;
}

export interface Block {
  id: string;
  type: string;
  text: string;
  level?: number;
  ordered?: boolean;
  marker?: string;
  depth?: number;
  rows?: string[][];
  indent?: boolean;
}

export interface DocView {
  doc: string;
  label: string;
  gate: string;
  v: number;
  latest: number;
  versions: { v: number; at: string }[];
  blocks: Block[];
  comments: Comment[];
  diff?: { op: string; text?: string; words?: [boolean, string][] }[];
  gateState: ReviewGate;
}

export interface ChatItem {
  id: string;
  source: string;
  title: string;
  preview?: string;
  cwd?: string;
  updatedAt?: string;
  messages: number;
  agentRun?: boolean;
  continue?: { cmd: string; cwd: string } | null;
}

export interface ChatGroup { source: string; name: string; count: number; items: ChatItem[]; error?: string }

export interface ChatMessage {
  role: 'you' | 'agent' | 'tool';
  text: string;
  at?: string;
  verb?: string;
  detail?: string;
  err?: boolean;
}
