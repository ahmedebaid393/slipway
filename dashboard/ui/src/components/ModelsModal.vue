<script setup lang="ts">
import { ref, reactive, computed, watch } from 'vue';
import Dialog from 'primevue/dialog';
import Button from 'primevue/button';
import Select from 'primevue/select';
import Message from 'primevue/message';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act, getJson } from '@/lib/api';
import { modelMeta, shortModel } from '@/lib/format';
import type { Runtime, RuntimeInfo, Tier } from '@/types';

const s = useSessionStore();
const ui = useUiStore();

const RT: Record<Runtime, string> = { claude: 'Claude', cursor: 'Cursor' };
const RUNTIMES: Runtime[] = ['claude', 'cursor'];
const TIERS: Record<Runtime, [Tier, string, string][]> = {
  claude: [['reason', 'Reason', 'Intent, spec, plan, reviews'], ['code', 'Code', 'Implement, fixes, verify'], ['fast', 'Fast', 'Intake, PRs, status, tracker']],
  cursor: [['reason', 'Reason', 'Intent, spec, plan, reviews, coordinator'], ['code', 'Code', 'Implement, fixes, verify'], ['fast', 'Fast', 'Intake, PRs, status, tracker']],
};
const PRESETS: Record<Runtime, string[]> = {
  claude: ['opus[1m]', 'sonnet[1m]', 'haiku', 'opus', 'sonnet'],
  cursor: [
    'gemini-4-neon[context=1m,reasoning_effort=medium]', 'gemini-4-carbon[context=1m,reasoning_effort=medium]',
    'claude-opus-5-5[context=1m,effort=medium,fast=false]', 'composer-2.5', 'composer-2.5-fast',
  ],
};
// the same rules as server.mjs: Claude runs take Anthropic models only
const MODEL_ID = /^[\w.-]{1,80}(\[[\w.=,-]{1,120}\])?$/;
const ANTHROPIC = /^((opus|sonnet|haiku)|claude-[\w.-]+)(\[1m\])?$/;
const validId = (rt: Runtime, id: string) => MODEL_ID.test(id) && (rt !== 'claude' || ANTHROPIC.test(id));

const open = computed(() => !!ui.models);
const scope = computed(() => ui.models?.scope || 'global');
const ticket = computed(() => (scope.value === 'ticket' ? s.ticketByKey(ui.models?.key) : null));
const info = computed(() => s.session.runtime);
const running = computed(() => ticket.value?.control?.run?.status === 'running');

const tab = ref<Runtime>('claude');
const runtime = ref('');
const vals = reactive<Record<Runtime, Record<Tier, string>>>({ claude: { reason: '', code: '', fast: '' }, cursor: { reason: '', code: '', fast: '' } });
const queries = reactive<Record<string, string>>({});
const list = reactive<Record<Runtime, string[]>>({ claude: [], cursor: [] });
const saving = ref(false);
let startRuntime = '';

async function loadList() {
  try { const r = await getJson<Record<Runtime, string[]>>('/api/model-list'); if (!r.notModified) Object.assign(list, r.json); } catch { /* suggestions are optional */ }
}
watch(open, (isOpen) => {
  if (!isOpen || !info.value) return;
  const own = scope.value === 'global' ? info.value.configured || {} : ticket.value?.models || {};
  for (const rt of RUNTIMES) for (const [tier] of TIERS[rt]) vals[rt][tier] = own[rt]?.[tier] || '';
  runtime.value = scope.value === 'global' ? info.value.default : ticket.value?.runtime || '';
  startRuntime = runtime.value;
  tab.value = (runtime.value || info.value.default) as Runtime;
  for (const k of Object.keys(queries)) delete queries[k];
  loadList();
});

// a Select can't show an empty value as selected, so "inherit" is this sentinel in the UI and '' when saved
const INHERIT = '__inherit';
const inherited = (rt: Runtime, tier: Tier) => info.value?.models?.[rt]?.[tier] || '';
function options(rt: Runtime, tier: Tier) {
  const ids = [...new Set([...PRESETS[rt], ...(list[rt] || [])])].filter((id) => rt !== 'claude' || ANTHROPIC.test(id));
  const cur = vals[rt][tier];
  if (cur && !ids.includes(cur)) ids.unshift(cur);
  const q = (queries[`${rt}.${tier}`] || '').trim();
  const out = [{ value: INHERIT, label: `${scope.value === 'global' ? 'Built-in default' : 'Same as every ticket'}${inherited(rt, tier) ? ` · ${shortModel(inherited(rt, tier))}` : ''}` }];
  for (const id of ids) {
    const m = modelMeta(id);
    out.push({ value: id, label: `${m.base}${m.tags.length ? ` · ${m.tags.join(' · ')}` : ''}${id === inherited(rt, tier) ? ' (default)' : ''}` });
  }
  if (q && !ids.includes(q) && validId(rt, q)) out.push({ value: q, label: `Use “${q}”` });
  return out;
}
const dirty = computed(() => runtime.value !== startRuntime);
const tierSummary = (rt: Runtime) => TIERS[rt].filter(([tier]) => vals[rt][tier]).length;
const close = () => { ui.models = null; };

async function send(body: Record<string, unknown>) {
  const r = await act<RuntimeInfo>('/api/models', 'models', { scope: scope.value, key: ticket.value?.key, ...body });
  if (scope.value === 'global') s.setRuntimeInfo(r);
}
async function save() {
  saving.value = true;
  try {
    if (dirty.value) {
      const r = await act<RuntimeInfo>('/api/runtime', 'runtime', { scope: scope.value, key: ticket.value?.key, runtime: runtime.value || null });
      if (scope.value === 'global') s.setRuntimeInfo(r);
    }
    await send({ models: Object.fromEntries(RUNTIMES.map((rt) => [rt, Object.fromEntries(TIERS[rt].map(([tier]) => [tier, (vals[rt][tier] || '').trim()]))])) });
    ui.notify(scope.value === 'global' ? 'Runtime and models saved' : `Saved for ${ticket.value?.key}`, 'ok');
    close(); s.refreshSoon();
  } catch (e) { ui.fail(e); } finally { saving.value = false; }
}
async function reset() {
  saving.value = true;
  try { await send({ reset: true }); ui.notify('Models reset', 'ok'); close(); s.refreshSoon(); } catch (e) { ui.fail(e); } finally { saving.value = false; }
}
const runtimeOptions = computed(() => [
  ...(scope.value === 'global' ? [] : [{ value: INHERIT, label: `Default (${info.value ? RT[info.value.default] : '—'})` }]),
  ...RUNTIMES.map((rt) => ({ value: rt, label: `${RT[rt]}${info.value?.available?.[rt] === false ? ' (not installed)' : ''}` })),
]);
</script>

<template>
  <Dialog :visible="open" modal :header="scope === 'global' ? 'Runtime and models' : `Runtime and models · ${ui.models?.key}`" class="w-[36rem] max-w-[95vw]" @update:visible="(v: boolean) => { if (!v) close(); }">
    <div v-if="info" class="flex flex-col gap-4">
      <Message v-if="running" severity="warn" :closable="false">A run is going for this ticket. Change its runtime and models once it has stopped.</Message>
      <p class="m-0 text-sm muted">
        {{ scope === 'global'
          ? 'Which agent runs your tickets, and which model each kind of work uses. Applies to every ticket unless a ticket sets its own.'
          : 'Applies to this ticket only. Leave a field on “Same as every ticket” to follow the global setting.' }}
      </p>

      <div class="flex flex-col gap-1.5">
        <label class="text-sm font-medium" for="models-runtime">Runs on</label>
        <Select input-id="models-runtime" :model-value="runtime || INHERIT" :options="runtimeOptions" option-value="value" option-label="label" :disabled="running" @update:model-value="(v: string) => { runtime = v === INHERIT ? '' : v; }" />
      </div>

      <div class="hairline flex gap-1 border-b" role="tablist" aria-label="Models for">
        <button
          v-for="rt in RUNTIMES"
          :key="rt"
          type="button"
          role="tab"
          :aria-selected="tab === rt"
          class="-mb-px border-b-2 px-3 py-2 text-sm font-medium transition-colors"
          :class="tab === rt ? 'border-primary text-primary' : 'border-transparent text-muted-color hover:text-color'"
          @click="tab = rt"
        >
          {{ RT[rt] }} models<span v-if="tierSummary(rt)" class="ml-1.5 rounded-full bg-primary px-1.5 text-[11px] text-primary-contrast">{{ tierSummary(rt) }}</span>
        </button>
      </div>

      <div v-for="rt in RUNTIMES" v-show="tab === rt" :key="rt" class="flex flex-col gap-3">
        <div v-for="[tier, label, role] in TIERS[rt]" :key="`${rt}-${tier}`" class="flex flex-col gap-1.5">
          <label class="text-sm font-medium" :for="`m-${rt}-${tier}`">{{ label }} <span class="font-normal muted">· {{ role }}</span></label>
          <Select
            :input-id="`m-${rt}-${tier}`"
            :model-value="vals[rt][tier] || INHERIT"
            :options="options(rt, tier)"
            option-value="value"
            option-label="label"
            filter
            :disabled="running"
            @update:model-value="(v: string) => { vals[rt][tier] = v === INHERIT ? '' : v; }"
            @filter="(e: { value: string }) => { queries[`${rt}.${tier}`] = e.value; }"
          />
        </div>
        <p class="m-0 text-xs muted">
          <template v-if="rt === 'claude'">Anthropic models only (directly or through your gateway): opus, sonnet, haiku or a claude-… id, optionally with [1m].</template>
          <template v-else>Search any Cursor model, or type your own id with parameters, e.g. composer-2.5 or model[context=1m,reasoning_effort=medium].</template>
        </p>
      </div>
    </div>
    <template #footer>
      <Button text severity="secondary" :disabled="saving || running" :label="scope === 'global' ? 'Reset to defaults' : 'Follow every ticket'" @click="reset" />
      <Button severity="secondary" outlined :disabled="saving" label="Cancel" @click="close" />
      <Button :loading="saving" :disabled="running" label="Save" @click="save" />
    </template>
  </Dialog>
</template>
