<script setup lang="ts">
import { computed } from 'vue';
import Button from 'primevue/button';
import Tag from 'primevue/tag';
import {
  PhCompass, PhSealCheck, PhMonitor, PhShieldCheck, PhUser, PhUsers, PhRobot, PhArrowRight, PhArrowSquareOut, PhCopy,
} from '@phosphor-icons/vue';
import KpiStrip from '@/components/KpiStrip.vue';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { useTerminalStore } from '@/stores/terminals';
import { STAGES, hours, usd, stageLabel, trackerName, tagSev, type Sev } from '@/lib/format';

const s = useSessionStore();
const ui = useUiStore();
const terminal = useTerminalStore();

const REPO = 'https://github.com/ahmedebaid393/slipway/blob/main';
const SANDBOX_CMD = 'slipway sandbox 1';
const RUNTIME: Record<string, string> = {
  ollama: 'Ollama (Free · Local)',
  claude: 'Claude Code',
  cursor: 'Cursor',
  codex: 'OpenAI Codex',
  gemini: 'Google Gemini',
};

const runtime = computed(() => RUNTIME[s.session.runtime?.default || ''] || '—');
const alerts = computed(() => s.session.macNotify || s.alertsOn);
const urgent = computed(() => s.tickets[0] || null);
const measured = computed(() => s.tickets.filter((t) => t.metrics && !t.sandbox));
const repos = computed(() => (s.session.repos?.length ? s.session.repos.join(', ') : 'your repos'));

// who owns each step: you at the two gates, a teammate at team review, the agents everywhere else
const flow = computed(() => [
  ...STAGES.filter((st) => st.key !== 'merged').map((st) => ({ ...st, who: st.gate ? 'you' : st.key === 'in-review' ? 'team' : 'agent' })),
  { key: 'release', label: 'Release', desc: 'You merge or let Slipway merge the PR, then ship and set Done', who: 'you', gateLabel: undefined },
]);
const WHO: Record<string, [string, typeof PhUser, Sev]> = { you: ['You', PhUser, 'primary'], team: ['Teammate', PhUsers, 'warn'], agent: ['Agents', PhRobot, 'secondary'] };

const FEATURES = computed(() => [
  { icon: PhCompass, title: 'The workflow', items: ['Ticket to merged PR: intake, intent, spec, plan, code, self-review, PRs', 'Test-first code in its own worktree, never your checkout', `${trackerName()} tickets, one PR per target branch`, 'PR watch fixes failing CI, conflicts with the merge target and new threads', 'Resumable: stop anywhere, continue where it left off'] },
  { icon: PhSealCheck, title: 'Review and gates', items: ['Two gates you own: intent and plan; nothing moves without you', 'Documents, not chat: rendered, versioned, with diffs', 'Comments with screenshots, each one answered by the agent', 'Approvals bound to versions: a changed document asks again', 'Up to 4 self-review passes: plan, repo rules, security'] },
  { icon: PhMonitor, title: 'Slipway Console, one place', items: ['Every ticket in the sidebar, the most urgent on top', 'Real-time WebSocket telemetry, KPIs, and interactive code diffs', 'A terminal dock with up to 6 real shells', 'Your Claude Code and Cursor chats, ready to continue', 'Per-run token breakdown, spend and active time per ticket'] },
  { icon: PhShieldCheck, title: 'Safe by design', items: ['A guard on every tool call, on Claude and on Cursor', 'Sandboxed implementer: its worktree and allow-listed hosts only', 'Never force-push, approve, resolve threads or push to a target branch', 'Merge only with green checks, zero threads, and the approval you require', 'Local and private: Slipway on 127.0.0.1, chats stay on your Mac'] },
]);

const TOUR = [
  ['Sidebar', 'Your tickets, the one that needs you most on top. A number means it is waiting for you.'],
  ['Now', 'The one thing to do on a ticket: a question to answer, a gate to review, what the agent is doing.'],
  ['Review', 'Read the intent, spec or plan. Hover a paragraph to comment (or press c), then approve or request changes.'],
  ['Agents · PRs · Activity', 'Every agent\'s full timeline, the pull requests, and the workflow and guard log.'],
  ['Chats', 'Your Claude Code and Cursor chats on this Mac. Continue any of them in the terminal.'],
  ['Terminal', 'A real shell under every page. Shift-click the button for another one.'],
];

const DOCS = [
  ['Onboarding: your first hour, on a made-up ticket', 'docs/onboarding.md'],
  ['Install it and run your first ticket', 'docs/getting-started.md'],
  ['Every stage and command', 'skills/slipway/README.md'],
  ['Slipway console guide', 'dashboard/README.md'],
  ['What it will never do, and how that is enforced', 'hooks/README.md'],
  ['Reviewing a PR it opened', 'docs/for-reviewers.md'],
];

async function copy(text: string) {
  try { await navigator.clipboard.writeText(text); ui.notify(`Copied: ${text}`, 'ok'); } catch { ui.notify('Copy is blocked here; select the text instead', 'info'); }
}
const STEP_NUM = 'flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary text-sm font-semibold text-primary-contrast';
</script>

<template>
  <div class="mx-auto flex max-w-5xl flex-col gap-14 px-8 py-12">
    <!-- hero -->
    <section class="flex flex-col gap-5">
      <Tag class="w-fit" severity="secondary" value="Runs on your Mac · Ollama, Claude, Cursor, Codex & Gemini" />
      <h1 class="m-0 text-4xl font-semibold leading-tight tracking-tight">You decide. <span class="text-primary">The agents do the chores.</span></h1>
      <p class="m-0 max-w-3xl text-lg leading-relaxed muted">
        Slipway takes a ticket from {{ trackerName() }} to a reviewed, merged pull request. Agents read the ticket, plan, code test-first,
        review their own diff, open the PRs and fix CI. You approve the intent and the plan, a teammate reviews the PR,
        and you ship.
      </p>
      <div class="flex flex-wrap items-center gap-3">
        <Button :disabled="!s.canWrite" label="Start a ticket" @click="ui.newTicket = true" />
        <Button v-if="urgent" severity="secondary" outlined @click="$router.push(`/${urgent.key}`)"><span>Go to {{ urgent.key }}</span><PhArrowRight :size="16" /></Button>
        <span class="text-sm muted">Works on {{ repos }} · runs on <b class="text-color">{{ runtime }}</b></span>
      </div>
      <p v-if="!s.canWrite" class="m-0 text-sm muted">This tab is view-only. Open Slipway from the Slipway app (or the link slipway-dashboard printed) to start tickets.</p>
    </section>

    <!-- workspace telemetry KPIs -->
    <KpiStrip :kpis="s.data?.kpis" :tickets="s.tickets" />

    <!-- how a ticket flows -->
    <section class="flex flex-col gap-4" aria-labelledby="flow">
      <div>
        <h2 id="flow" class="m-0 text-xl font-semibold">How a ticket flows</h2>
        <p class="m-0 mt-1 text-sm muted">You never create a branch, write a commit message, open a PR or copy a link into the tracker.</p>
      </div>
      <ol class="m-0 grid list-none gap-3 p-0 sm:grid-cols-2 lg:grid-cols-4">
        <li v-for="(st, n) in flow" :key="st.key" class="sheet flex flex-col gap-2 p-4 transition-shadow duration-200 hover:shadow-md" :class="st.who === 'you' ? 'ring-1 ring-primary' : ''">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold muted tabular">Step {{ n + 1 }}</span>
            <Tag :severity="tagSev(WHO[st.who][2])"><component :is="WHO[st.who][1]" :size="12" class="mr-1" />{{ WHO[st.who][0] }}</Tag>
          </div>
          <h3 class="m-0 text-base font-semibold">{{ st.label }}<span v-if="st.gateLabel" class="ml-2 text-xs font-normal text-primary">{{ st.gateLabel }}</span></h3>
          <p class="m-0 text-sm muted">{{ st.desc }}</p>
        </li>
      </ol>
    </section>

    <!-- the track record: one row per ticket that reached in-review -->
    <section v-if="measured.length" class="flex flex-col gap-3" aria-labelledby="record">
      <div>
        <h2 id="record" class="m-0 text-xl font-semibold">Track record</h2>
        <p class="m-0 mt-1 text-sm muted">What each ticket cost you and the machine. Fewer step-ins and blocks over time is the sign it is getting stable.</p>
      </div>
      <div class="sheet overflow-x-auto">
        <table class="w-full border-collapse text-sm">
          <thead><tr class="hairline border-b text-left muted"><th class="p-3 font-medium">Ticket</th><th class="p-3 font-medium">Stage</th><th class="p-3 font-medium">To PRs</th><th class="p-3 font-medium">Step-ins</th><th class="p-3 font-medium">Blocked</th><th class="p-3 font-medium">Cost</th></tr></thead>
          <tbody>
            <tr v-for="t in measured" :key="t.key" class="hairline border-b last:border-0">
              <td class="p-3"><router-link :to="`/${t.key}`" class="font-semibold text-primary no-underline hover:underline">{{ t.key }}</router-link></td>
              <td class="p-3">{{ stageLabel(t.stage) }}</td>
              <td class="p-3 tabular">{{ hours(t.metrics?.leadTime.hoursToPr) }}</td>
              <td class="p-3 tabular">{{ t.metrics?.interventions.total }}</td>
              <td class="p-3 tabular">{{ t.metrics?.blockedCount }}</td>
              <td class="p-3 tabular">{{ usd(t.metrics?.cost.totalUsd) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- onboarding -->
    <section class="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]" aria-labelledby="start">
      <div class="flex flex-col gap-4">
        <div>
          <h2 id="start" class="m-0 text-xl font-semibold">Your first hour</h2>
          <p class="m-0 mt-1 text-sm muted">Already installed? Then this is all there is.</p>
        </div>
        <ol class="sheet m-0 flex list-none flex-col p-0">
          <li class="hairline flex gap-4 border-b p-4">
            <span :class="STEP_NUM">1</span>
            <div class="flex min-w-0 flex-1 flex-col gap-2">
              <b class="text-sm">Choose where the agents run</b>
              <p class="m-0 text-sm muted">Claude Code (Anthropic directly, or through your gateway), or Cursor with your Cursor credits. Same stages, gates and guard. Now: <b class="text-color">{{ runtime }}</b>.</p>
              <Button class="w-fit" size="small" severity="secondary" outlined :disabled="!s.canWrite" label="Runtime and models" @click="ui.models = { scope: 'global' }" />
            </div>
          </li>
          <li class="hairline flex gap-4 border-b p-4">
            <span :class="STEP_NUM">2</span>
            <div class="flex min-w-0 flex-1 flex-col gap-2">
              <b class="text-sm">Try it on a made-up ticket</b>
              <p class="m-0 text-sm muted">Builds SBX-1, a small story to practise the gates on. Nothing reaches the tracker or GitHub. Run it in the slipway folder:</p>
              <button type="button" class="hairline mono flex w-fit items-center gap-2 rounded-lg border bg-surface-50 px-2.5 py-1.5 text-xs dark:bg-surface-950" title="Copy" @click="copy(SANDBOX_CMD)">{{ SANDBOX_CMD }}<PhCopy :size="14" /></button>
              <Button class="w-fit" text size="small" severity="secondary" :disabled="!s.canWrite" label="Open a terminal" @click="terminal.open()" />
            </div>
          </li>
          <li class="hairline flex gap-4 border-b p-4">
            <span :class="STEP_NUM">3</span>
            <div class="flex min-w-0 flex-1 flex-col gap-2">
              <b class="text-sm">Know when you're needed</b>
              <p class="m-0 text-sm muted">{{ s.session.macNotify ? 'Mac notifications are on: Slipway tells you even with this page closed.' : alerts ? 'Desktop alerts are on for anything that needs you.' : 'Turn on desktop alerts so a waiting gate or question finds you.' }}</p>
              <Button v-if="!alerts" class="w-fit" size="small" severity="secondary" outlined label="Turn on alerts" @click="s.toggleAlerts()" />
            </div>
          </li>
          <li class="flex gap-4 p-4">
            <span :class="STEP_NUM">4</span>
            <div class="flex min-w-0 flex-1 flex-col gap-2">
              <b class="text-sm">Run a real ticket</b>
              <p class="m-0 text-sm muted">Pick a small bug with clear acceptance criteria. Be picky at the two gates: that's the cheapest moment to change course.</p>
              <Button class="w-fit" size="small" :disabled="!s.canWrite" label="Start a ticket" @click="ui.newTicket = true" />
            </div>
          </li>
        </ol>
      </div>

      <div class="flex flex-col gap-4">
        <div>
          <h2 class="m-0 text-xl font-semibold">Find your way around</h2>
          <p class="m-0 mt-1 text-sm muted">Each screen has one job.</p>
        </div>
        <dl class="sheet m-0 flex flex-col p-0">
          <div v-for="[term, text] in TOUR" :key="term" class="hairline flex flex-col gap-0.5 border-b px-4 py-3 last:border-0">
            <dt class="text-sm font-semibold">{{ term }}</dt>
            <dd class="m-0 text-sm muted">{{ text }}</dd>
          </div>
        </dl>
      </div>
    </section>

    <!-- features -->
    <section class="flex flex-col gap-4" aria-labelledby="features">
      <h2 id="features" class="m-0 text-xl font-semibold">What you get</h2>
      <div class="grid gap-4 md:grid-cols-2">
        <article v-for="f in FEATURES" :key="f.title" class="sheet flex flex-col gap-3 p-5">
          <div class="flex items-center gap-2.5">
            <span class="flex h-9 w-9 items-center justify-center rounded-lg bg-primary/10 text-primary"><component :is="f.icon" :size="18" /></span>
            <h3 class="m-0 text-base font-semibold">{{ f.title }}</h3>
          </div>
          <ul class="m-0 flex list-disc flex-col gap-1.5 pl-5 text-sm marker:text-primary">
            <li v-for="i in f.items" :key="i">{{ i }}</li>
          </ul>
        </article>
      </div>
    </section>

    <!-- docs -->
    <section class="flex flex-col gap-4" aria-labelledby="docs">
      <h2 id="docs" class="m-0 text-xl font-semibold">Read more</h2>
      <ul class="sheet m-0 grid list-none gap-0 overflow-hidden p-0 md:grid-cols-2">
        <li v-for="[label, path] in DOCS" :key="path">
          <a :href="`${REPO}/${path}`" target="_blank" rel="noopener noreferrer" class="row-hover flex items-center justify-between gap-3 px-4 py-3 text-sm text-color no-underline">
            <span>{{ label }}</span><PhArrowSquareOut :size="14" class="shrink-0 text-primary" />
          </a>
        </li>
      </ul>
    </section>
  </div>
</template>
