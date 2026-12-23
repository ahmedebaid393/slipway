import { ref, reactive, computed, watch } from 'vue';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act, getJson } from '@/lib/api';
import { modelMeta, shortModel } from '@/lib/format';
import type { ProviderMeta, Runtime, RuntimeInfo, Tier } from '@/types';

export const RUNTIMES: Runtime[] = ['ollama', 'claude', 'cursor', 'codex', 'gemini'];
export const RT: Record<Runtime, string> = {
  ollama: 'Ollama',
  claude: 'Claude',
  cursor: 'Cursor',
  codex: 'Codex',
  gemini: 'Gemini',
};

export const TIERS: [Tier, string, string][] = [
  ['reason', 'Reason', 'Intent, spec, plan, reviews'],
  ['code', 'Code', 'Implement, fixes, verify'],
  ['fast', 'Fast', 'Intake, PRs, status, tracker'],
];

export const INHERIT = '__inherit';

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

export function useModelsForm() {
  const s = useSessionStore();
  const ui = useUiStore();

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

  const inherited = (rt: Runtime, tier: Tier) => info.value?.models?.[rt]?.[tier] || '';
  const presetsOf = (rt: Runtime) =>
    providerMap.value[rt]?.presets?.length ? providerMap.value[rt]!.presets : FALLBACK_PRESETS[rt];

  const ollamaInstalledSet = computed(() => {
    const set = new Set<string>();
    for (const name of info.value?.ollamaInstalled || []) {
      set.add(name);
      if (name.endsWith(':latest')) set.add(name.slice(0, -7));
      else if (!name.includes(':')) set.add(`${name}:latest`);
    }
    return set;
  });
  const hasOllamaLive = computed(() => (info.value?.ollamaInstalled?.length || 0) > 0);
  const isOllamaPulled = (id: string) =>
    ollamaInstalledSet.value.has(id) || (!id.includes(':') && ollamaInstalledSet.value.has(`${id}:latest`));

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
  const selectedProvider = computed<Runtime>(() => (runtime.value || info.value?.default || 'ollama') as Runtime);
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

  return {
    ui, open, scope, info, running, tab, runtime, ollamaUrl, vals, queries, saving,
    missingOllamaModels, options, tierSummary, selectedProvider, selectedUnavailable,
    installHintFor, modelHintFor, runtimeOptions, close, save, reset,
  };
}
