// The shapes Slipway's FastAPI server sends (/api/session, /api/overview, /api/diff, /api/policy, WS /api/ws/telemetry).
// Everything that comes from tickets, PRs, diffs and transcripts is untrusted text: it is only rendered through Vue's text interpolation.

export type Owner = 'you' | 'blocked' | 'others' | 'agents' | 'done';
export type Level = 'blocked' | 'you' | 'warn' | 'others' | 'done';
export type Runtime = 'ollama' | 'claude' | 'cursor' | 'codex' | 'gemini';
export type Tier = 'reason' | 'code' | 'fast';
export type ModelsByRuntime = Partial<Record<Runtime, Partial<Record<Tier, string>>>>;

export interface ProviderMeta {
  id: Runtime;
  label: string;
  kind: 'local_api' | 'cli';
  cliBin: string;
  free: boolean;
  costMode: 'free' | 'usd' | 'credits';
  defaultModels: Record<Tier, string>;
  presets: string[];
  installHint: string;
  modelHint: string;
}

export interface Tracker { type: 'jira' | 'github'; project: string; site: string | null; repo: string | null }

export interface RuntimeInfo {
  default: Runtime;
  available: Partial<Record<Runtime, boolean>>;
  models: Partial<Record<Runtime, Record<Tier, string>>>;
  configured: ModelsByRuntime;
  autoApprove: boolean;
  providers?: ProviderMeta[];
  ollamaBaseUrl?: string;
  ollamaInstalled?: string[];
}

export interface Session {
  canWrite: boolean;
  login: string | null;
  macNotify: boolean;
  runtime: RuntimeInfo | null;
  restartPending?: boolean;
  project?: string;
  tracker?: Tracker;
  targets?: string[];
  mergeTarget?: string;
  repos?: string[];
}

export interface Question { question: string; header?: string; multiSelect?: boolean; options?: { label: string; description?: string }[] }
export interface Pending {
  id: string;
  kind: 'question' | 'plan' | 'tool';
  at?: string;
  questions?: Question[];
  text?: string;
  detail?: string;
  summary?: string;
  verb?: string;
  always?: boolean;
  rules?: string[];
}

export interface Run {
  id?: string;
  status: 'running' | 'waiting' | 'done' | 'failed' | 'stopped';
  prompt: string;
  runtime?: Runtime;
  startedAt?: string;
  endedAt?: string;
  cost?: number | null;
  error?: string;
  result?: string;
  sessionId?: string;
  pending?: Pending[];
}

export interface AttentionItem {
  level: Level;
  title: string;
  detail?: string;
  hint?: string;
  command?: string | null;
  run?: string;
  url?: string;
  agentId?: string;
  at?: string;
  key?: string;
  control?: 'continue' | 'resume' | 'unblock';
  review?: { doc: string };
  pending?: Pending;
}

export interface Checks { passed: number; failed: number; pending: number; failing: string[] }
export interface Pr {
  base: string;
  number: number;
  url?: string;
  state?: 'OPEN' | 'MERGED' | 'CLOSED';
  isDraft?: boolean;
  mergeable?: string;
  reviewDecision?: string;
  openThreads?: number;
  answeredThreads?: number;
  checks?: Checks;
  loading?: boolean;
  error?: string;
  repo?: string;
}

export interface Work {
  branch?: string;
  worktree?: string;
  rounds?: Record<string, number>;
  git?: { commits: { sha: string; subject: string; at: string }[]; uncommitted: { code: string; file: string }[]; error?: string } | null;
  prs?: Pr[];
}

export interface Tokens { input: number; output: number; cacheRead: number; cacheWrite: number }
export interface SpendByGroup { build?: number; review?: number; coord?: number }

export interface Kpis {
  inFlight?: number;
  merged?: number;
  running?: number;
  needsYou?: number;
  spend?: number;
  activeMs?: number;
  commits?: number;
  prsOpen?: number;
}

export interface Agent {
  id: string;
  kind: 'coordinator' | 'headless' | 'subagent';
  role: string;
  status: 'running' | 'paused' | 'done' | 'failed' | 'stopped' | 'idle';
  runtime?: Runtime;
  sessionId?: string;
  model?: string;
  rateSource?: string;
  description?: string;
  startedAt?: string;
  lastAt?: string;
  now?: string;
  cost?: number;
  counts: { tools: number; errors: number };
  tokens?: Tokens;
  todos?: { text: string; status: string }[];
  waiting?: { kind: string; text: string; since: string } | null;
  result?: { text?: string; turns?: number | null; durationMs?: number } | null;
}

export interface ReviewDoc { doc: string; label: string; gate: string }
export interface GateDecision { decision: 'approve' | 'changes' | 'stop'; by: string; at: string }
export interface ReviewGate { waiting?: boolean; pendingAt?: string; decidedSinceWaiting?: boolean; decision?: GateDecision; label?: string }
export interface ReviewSummary { docs: ReviewDoc[]; open: Record<string, number>; gates: Record<string, ReviewGate> }

export interface Metrics {
  leadTime: { hoursToPr: number | null };
  interventions: { total: number; gateDecisions: number; allows: number; answers: number };
  cost: { totalUsd: number | null; headlessUsd: number | null; uiUsd: number | null };
  blockedCount: number;
  continuations: number;
}

export interface Lock { owner: string; startedAt: string; what: string; stale?: boolean }
export interface LogLine { ts?: string; text: string }
export interface GuardLine { ts?: string; decision: 'deny' | 'ask'; reason: string; tool?: string; input?: string }

export interface Ticket {
  key: string;
  sandbox?: boolean;
  finished?: boolean;
  stage?: string;
  type?: string;
  kind?: string;
  repos?: string[];
  blocked?: string | { stage?: string; repo?: string; reason?: string } | null;
  runtime?: Runtime | null;
  models?: ModelsByRuntime | null;
  mergeTarget?: string;
  targets?: string[];
  requireApproval?: boolean;
  info?: { summary?: string | null; issueType?: string | null };
  headline?: { owner: Owner; text: string };
  attention?: AttentionItem[];
  agents: Agent[];
  work: Record<string, Work>;
  log: LogLine[];
  guard: GuardLine[];
  gates?: Record<string, { approvedAt?: string } | null>;
  review?: ReviewSummary | null;
  control?: { stopped?: boolean; run?: Run | null; watch?: unknown } | null;
  watch?: { cron?: string | null } | null;
  lock?: Lock | null;
  metrics?: Metrics | null;
  stages?: { key: string; startedAt: string | null; endedAt: string | null }[];
  effort?: { cost?: { total?: number; byGroup?: SpendByGroup }; time?: { activeMs?: number } };
  cost?: number;
  createdAt?: string | null;
}

export interface Overview {
  tickets: Ticket[];
  attention: AttentionItem[];
  kpis?: Kpis;
  stop?: boolean;
  restartPending?: boolean;
  build?: string;
}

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

export interface Block { id: string; type: string; text: string; level?: number; ordered?: boolean; marker?: string; depth?: number; rows?: string[][]; indent?: boolean }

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
export interface ChatMessage { role: 'you' | 'agent' | 'tool'; text: string; at?: string; verb?: string; detail?: string; err?: boolean }
