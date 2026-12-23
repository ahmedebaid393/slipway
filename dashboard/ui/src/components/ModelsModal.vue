<script setup lang="ts">
import Dialog from 'primevue/dialog';
import Button from 'primevue/button';
import Select from 'primevue/select';
import InputText from 'primevue/inputtext';
import Message from 'primevue/message';
import Tag from 'primevue/tag';
import { INHERIT, RT, RUNTIMES, TIERS, useModelsForm } from '@/composables/useModelsForm';
import type { Runtime } from '@/types';

const {
  ui, open, scope, info, running, tab, runtime, ollamaUrl, vals, queries, saving,
  missingOllamaModels, options, tierSummary, selectedProvider, selectedUnavailable,
  installHintFor, modelHintFor, runtimeOptions, close, save, reset,
} = useModelsForm();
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
