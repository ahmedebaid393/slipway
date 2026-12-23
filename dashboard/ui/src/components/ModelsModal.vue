<script setup lang="ts">
import { ref, reactive, computed, watch } from 'vue';
import Dialog from 'primevue/dialog';
import Button from 'primevue/button';
import Select from 'primevue/select';
import InputText from 'primevue/inputtext';
import Message from 'primevue/message';
import Tag from 'primevue/tag';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act, getJson } from '@/lib/api';
import { modelMeta, shortModel } from '@/lib/format';
import type { ProviderMeta, Runtime, RuntimeInfo, Tier } from '@/types';

const s = useSessionStore();
const ui = useUiStore();

const RUNTIMES: Runtime[] = ['ollama', 'claude', 'cursor', 'codex', 'gemini'];
const RT: Record<Runtime, string> = {
  ollama: 'Ollama',
  claude: 'Claude',
  cursor: 'Cursor',
  codex: 'Codex',
  gemini: 'Gemini',
};

const TIERS: [Tier, string, string][] = [
  ['reason', 'Reason', 'Intent, spec, plan, reviews'],
  ['code', 'Code', 'Implement, fixes, verify'],
  ['fast', 'Fast', 'Intake, PRs, status, tracker'],
];

const FALLBACK_PRESETS: Record<Runtime, string[]> = {
  ollama: ['devstral-small-2', 'qwen3-coder:30b', 'qwen2.5-coder:14b', 'qwen3:8b', 'qwen2.5-coder:7b', 'deepseek-r1:14b'],
  claude: ['opus[1m]', 'sonnet[1m]', 'haiku', 'opus', 'sonnet'],
  cursor: [
    'gemini-4-neon[context=1m,reasoning_effort=medium]',
    'gemini-4-carbon[context=1m,reasoning_effort=medium]',
    'claude-opus-5-5[context=1m,effort=medium,fast=false]',
    'composer-2.5',
    'composer-2.5-fast',
  ],
  codex: ['o3', 'gpt-5-codex', 'gpt-5', 'gpt-5-mini', 'o4-mini'],
  gemini: ['gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.5-flash-lite'],
};

const FALLBACK_HINTS: Record<Runtime, { install: string; model: string }> = {
  ollama: {
    install: 'brew install ollama && brew services start ollama && ollama pull qwen2.5-coder:14b',
    model: 'Free local models served by Ollama (e.g. qwen2.5-coder:14b, llama3.3:70b). Pulled models are discovered automatically.',
  },
  claude: {
    install: 'npm install -g @anthropic-ai/claude-code && claude login',
    model: 'Anthropic models only (direct or through your gateway): opus, sonnet, haiku or a claude-… id, optionally with [1m].',
  },
  cursor: {
    install: 'Install Cursor CLI (`agent`) and run: agent login',
    model: 'Search any Cursor model, or type your own id with parameters, e.g. composer-2.5 or model[context=1m,reasoning_effort=medium].',
  },
  codex: {
    install: 'npm install -g @openai/codex && codex login',
    model: 'OpenAI Codex CLI models, e.g. o3, gpt-5-codex, gpt-5-mini, or o4-mini.',
  },
  gemini: {
    install: 'npm install -g @google/gemini-cli && gemini',
    model: 'Google Gemini CLI models, e.g. gemini-2.5-pro or gemini-2.5-flash.',
  },
};

// Matches server MODEL_ID_RE (supports Ollama :tags and /namespaces)
const MODEL_ID = /^[\w./:-]{1,120}(\[[\w.=,-]{1,120}\])?$/;
const ANTHROPIC = /^((opus|sonnet|haiku)|claude-[\w.-]+)(\[1m\])?$/;
const validId = (rt: Runtime, id: string) => MODEL_ID.test(id) && (rt !== 'claude' || ANTHROPIC.test(id));

const open = computed(() => !!ui.models);
const scope = computed(() => ui.models?.scope || 'global');
const ticket = computed(() => (scope.value === 'ticket' ? s.ticketByKey(ui.models?.key) : null));
const info = computed(() => s.session.runtime);
const running = computed(() => ticket.value?.control?.run?.status === 'running');

const providerMap = computed<Partial<Record<Runtime, ProviderMeta>>>(() => {
  const map: Partial<Record<Runtime, ProviderMeta>> = {};
  for (const p of info.value?.providers || []) map[p.id] = p;
  return map;
});

const tab = ref<Runtime>('ollama');
const runtime = ref('');
const ollamaUrl = ref('http://127.0.0.1:11434');
const vals = reactive<Record<Runtime, Record<Tier, string>>>({
  ollama: { reason: '', code: '', fast: '' },
  claude: { reason: '', code: '', fast: '' },
  cursor: { reason: '', code: '', fast: '' },
  codex: { reason: '', code: '', fast: '' },
  gemini: { reason: '', code: '', fast: '' },
});
const queries = reactive<Record<string, string>>({});
const list = reactive<Record<Runtime, string[]>>({
  ollama: [],
  claude: [],
  cursor: [],
  codex: [],
  gemini: [],
});
const saving = ref(false);
let startRuntime = '';
let startOllamaUrl = '';

async function loadList() {
  try {
    const r = await getJson<Partial<Record<Runtime, string[]>>>('/api/model-list');
    if (!r.notModified) {
      for (const rt of RUNTIMES) {
        if (Array.isArray(r.json[rt])) list[rt] = r.json[rt] || [];
      }
    }
  } catch { /* suggestions are optional */ }
}

watch(open, (isOpen) => {
  if (!isOpen || !info.value) return;
  const own = scope.value === 'global' ? info.value.configured || {} : ticket.value?.models || {};
  for (const rt of RUNTIMES) {
    for (const [tier] of TIERS) vals[rt][tier] = own[rt]?.[tier] || '';
  }
  runtime.value = scope.value === 'global' ? info.value.default : ticket.value?.runtime || '';
  startRuntime = runtime.value;
  ollamaUrl.value = info.value.ollamaBaseUrl || 'http://127.0.0.1:11434';
  startOllamaUrl = ollamaUrl.value;
  const activeRt = (runtime.value || info.value.default) as Runtime;
  tab.value = RUNTIMES.includes(activeRt) ? activeRt : 'ollama';
  for (const k of Object.keys(queries)) delete queries[k];
  loadList();
});

const INHERIT = '__inherit';
const inherited = (rt: Runtime, tier: Tier) => info.value?.models?.[rt]?.[tier] || '';
function presetsOf(rt: Runtime): string[] {
  return providerMap.value[rt]?.presets?.length ? providerMap.value[rt]!.presets : FALLBACK_PRESETS[rt];
}

const ollamaInstalledSet = computed(() => {
  const arr = info.value?.ollamaInstalled || [];
  const s = new Set<string>();
  for (const name of arr) {
    s.add(name);
    if (name.endsWith(':latest')) s.add(name.slice(0, -7));
    else if (!name.includes(':')) s.add(`${name}:latest`);
  }
  return s;
});
const hasOllamaLive = computed(() => (info.value?.ollamaInstalled?.length || 0) > 0);
const isOllamaPulled = (id: string) => {
  if (ollamaInstalledSet.value.has(id)) return true;
  if (!id.includes(':')) return ollamaInstalledSet.value.has(`${id}:latest`);
  return false;
};
const missingOllamaModels = computed(() => {
  if (tab.value !== 'ollama' || !hasOllamaLive.value) return [];
  const missing = new Set<string>();
  for (const [tier] of TIERS) {
    const effective = (vals.ollama[tier] || '').trim() || inherited('ollama', tier);
    if (effective && !isOllamaPulled(effective)) missing.add(effective);
  }
  return [...missing];
});

function options(rt: Runtime, tier: Tier) {
  const ids = [...new Set([...(list[rt] || []), ...presetsOf(rt)])].filter(
    (id) => rt !== 'claude' || ANTHROPIC.test(id),
  );
  const cur = vals[rt][tier];
  if (cur && !ids.includes(cur)) ids.unshift(cur);
  const q = (queries[`${rt}.${tier}`] || '').trim();
  const defId = inherited(rt, tier);
  const defStatus = rt === 'ollama' && hasOllamaLive.value && defId
    ? (isOllamaPulled(defId) ? ' · installed' : ' · not pulled')
    : '';
  const out = [{
    value: INHERIT,
    label: `${scope.value === 'global' ? 'Built-in default' : 'Same as every ticket'}${defId ? ` · ${shortModel(defId)}` : ''}${defStatus}`,
  }];
  for (const id of ids) {
    const m = modelMeta(id);
    const status = rt === 'ollama' && hasOllamaLive.value
      ? (isOllamaPulled(id) ? ' · installed' : ' · not pulled')
      : '';
    out.push({
      value: id,
      label: `${m.base}${m.tags.length ? ` · ${m.tags.join(' · ')}` : ''}${id === defId ? ' (default)' : ''}${status}`,
    });
  }
  if (q && !ids.includes(q) && validId(rt, q)) out.push({ value: q, label: `Use “${q}”` });
  return out;
}

const dirtyRuntime = computed(() => runtime.value !== startRuntime);
const dirtyOllamaUrl = computed(() => scope.value === 'global' && ollamaUrl.value.trim() !== startOllamaUrl.trim());
const tierSummary = (rt: Runtime) => TIERS.filter(([tier]) => vals[rt][tier]).length;
const selectedProvider = computed<Runtime>(() => ((runtime.value || info.value?.default || 'ollama') as Runtime));
const selectedUnavailable = computed(() => info.value?.available?.[selectedProvider.value] === false);
const installHintFor = (rt: Runtime) => providerMap.value[rt]?.installHint || FALLBACK_HINTS[rt].install;
const modelHintFor = (rt: Runtime) => providerMap.value[rt]?.modelHint || FALLBACK_HINTS[rt].model;
const close = () => { ui.models = null; };

async function send(body: Record<string, unknown>) {
  const r = await act<RuntimeInfo>('/api/models', 'models', { scope: scope.value, key: ticket.value?.key, ...body });
  if (scope.value === 'global') s.setRuntimeInfo(r);
}

async function save() {
  saving.value = true;
  try {
    if (dirtyRuntime.value || dirtyOllamaUrl.value) {
      const payload: Record<string, unknown> = { scope: scope.value, key: ticket.value?.key };
      if (dirtyRuntime.value) payload.runtime = runtime.value || null;
      if (dirtyOllamaUrl.value) payload.ollamaBaseUrl = ollamaUrl.value.trim();
      const r = await act<RuntimeInfo>('/api/runtime', 'runtime', payload);
      if (scope.value === 'global') s.setRuntimeInfo(r);
    }
    await send({
      models: Object.fromEntries(
        RUNTIMES.map((rt) => [rt, Object.fromEntries(TIERS.map(([tier]) => [tier, (vals[rt][tier] || '').trim()]))]),
      ),
    });
    ui.notify(scope.value === 'global' ? 'Runtime and models saved' : `Saved for ${ticket.value?.key}`, 'ok');
    close();
    s.refreshSoon();
  } catch (e) {
    ui.fail(e);
  } finally {
    saving.value = false;
  }
}

async function reset() {
  saving.value = true;
  try {
    await send({ reset: true });
    ui.notify('Models reset', 'ok');
    close();
    s.refreshSoon();
  } catch (e) {
    ui.fail(e);
  } finally {
    saving.value = false;
  }
}

const runtimeOptions = computed(() => [
  ...(scope.value === 'global'
    ? []
    : [{ value: INHERIT, label: `Default (${info.value ? RT[info.value.default] || info.value.default : '—'})` }]),
  ...RUNTIMES.map((rt) => {
    const avail = info.value?.available?.[rt];
    const tags: string[] = [];
    if (rt === 'ollama') tags.push('free · local');
    if (avail === false) tags.push('not installed');
    else if (avail === true) tags.push('ready');
    return { value: rt, label: `${RT[rt]}${tags.length ? ` (${tags.join(', ')})` : ''}` };
  }),
]);
</script>

<template>
  <Dialog :visible="open" modal :header="scope === 'global' ? 'Runtime and models' : `Runtime and models · ${ui.models?.key}`" class="w-[38rem] max-w-[95vw]" @update:visible="(v: boolean) => { if (!v) close(); }">
    <div v-if="info" class="flex flex-col gap-4">
      <Message v-if="running" severity="warn" :closable="false">A run is going for this ticket. Change its runtime and models once it has stopped.</Message>
      <p class="m-0 text-sm muted">
        {{ scope === 'global'
          ? 'Which provider runs your tickets, and which model each tier uses. Defaults to any installed CLI, falling back to free local Ollama.'
          : 'Applies to this ticket only. Leave a field on “Same as every ticket” to follow the global setting.' }}
      </p>

      <div class="flex flex-col gap-1.5">
        <label class="text-sm font-medium" for="models-runtime">Runs on</label>
        <Select
          input-id="models-runtime"
          :model-value="runtime || INHERIT"
          :options="runtimeOptions"
          option-value="value"
          option-label="label"
          :disabled="running"
          @update:model-value="(v: string) => { runtime = v === INHERIT ? '' : v; if (v !== INHERIT && RUNTIMES.includes(v as Runtime)) tab = v as Runtime; }"
        />
      </div>

      <Message v-if="selectedUnavailable" severity="info" :closable="false">
        <div class="flex flex-col gap-1 text-xs">
          <span><b>{{ RT[selectedProvider] }}</b> is not detected on this Mac yet.</span>
          <code class="rounded bg-surface-100 px-1.5 py-0.5 text-[11px] dark:bg-surface-800">{{ installHintFor(selectedProvider) }}</code>
        </div>
      </Message>

      <div class="hairline flex flex-wrap gap-1 border-b" role="tablist" aria-label="Models for">
        <button
          v-for="rt in RUNTIMES"
          :key="rt"
          type="button"
          role="tab"
          :aria-selected="tab === rt"
          class="-mb-px flex items-center gap-1.5 border-b-2 px-2.5 py-2 text-sm font-medium transition-colors"
          :class="tab === rt ? 'border-primary text-primary' : 'border-transparent text-muted-color hover:text-color'"
          @click="tab = rt"
        >
          <span>{{ RT[rt] }}</span>
          <Tag v-if="rt === 'ollama'" severity="success" value="Free" class="!px-1 !py-0 !text-[10px] !leading-4" />
          <span v-if="tierSummary(rt)" class="rounded-full bg-primary px-1.5 text-[11px] text-primary-contrast">{{ tierSummary(rt) }}</span>
        </button>
      </div>

      <div class="flex flex-col gap-3">
        <div v-if="tab === 'ollama' && scope === 'global'" class="flex flex-col gap-1.5">
          <label class="text-sm font-medium" for="ollama-base-url">Ollama server URL</label>
          <InputText
            id="ollama-base-url"
            v-model="ollamaUrl"
            placeholder="http://127.0.0.1:11434"
            :disabled="running"
          />
        </div>
        <div v-for="[tier, label, role] in TIERS" :key="`${tab}-${tier}`" class="flex flex-col gap-1.5">
          <label class="text-sm font-medium" :for="`m-${tab}-${tier}`">{{ label }} <span class="font-normal muted">· {{ role }}</span></label>
          <Select
            :input-id="`m-${tab}-${tier}`"
            :model-value="vals[tab][tier] || INHERIT"
            :options="options(tab, tier)"
            option-value="value"
            option-label="label"
            filter
            :disabled="running"
            @update:model-value="(v: string) => { vals[tab][tier] = v === INHERIT ? '' : v; }"
            @filter="(e: { value: string }) => { queries[`${tab}.${tier}`] = e.value; }"
          />
        </div>
        <Message v-if="missingOllamaModels.length" severity="warn" :closable="false">
          <div class="flex flex-col gap-1 text-xs">
            <span>Not pulled in Ollama yet — pull before running a ticket:</span>
            <code v-for="m in missingOllamaModels" :key="m" class="rounded bg-surface-100 px-1.5 py-0.5 text-[11px] dark:bg-surface-800">ollama pull {{ m }}</code>
          </div>
        </Message>
        <p class="m-0 text-xs muted">{{ modelHintFor(tab) }}</p>
      </div>
    </div>
    <template #footer>
      <Button text severity="secondary" :disabled="saving || running" :label="scope === 'global' ? 'Reset to defaults' : 'Follow every ticket'" @click="reset" />
      <Button severity="secondary" outlined :disabled="saving" label="Cancel" @click="close" />
      <Button :loading="saving" :disabled="running" label="Save" @click="save" />
    </template>
  </Dialog>
</template>
