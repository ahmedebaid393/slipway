<script setup lang="ts">
import { ref } from 'vue';
import Message from 'primevue/message';
import InputText from 'primevue/inputtext';
import Button from 'primevue/button';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';

// Only the page opened with slipway-dashboard's launch link can comment, approve or run anything: this lets you
// paste that link into a view-only tab instead of hunting for the right one.
const s = useSessionStore();
const ui = useUiStore();
const link = ref('');
function unlock() {
  const t = (link.value.match(/[?&]t=([\w-]+)/) || link.value.trim().match(/^([\w-]{20,})$/) || [])[1];
  if (!t) { ui.notify('That isn\'t the launch link. It looks like http://127.0.0.1:4370/?t=…', 'info'); return; }
  location.href = `/?t=${encodeURIComponent(t)}&r=${encodeURIComponent(location.hash)}`;
}
</script>

<template>
  <div v-if="s.sessionLoaded && !s.canWrite" class="hairline border-b bg-surface-0 px-6 py-3 dark:bg-surface-900">
    <Message severity="warn" :closable="false">
      <div class="flex flex-wrap items-center gap-3">
        <span>This tab is view-only. Open slipway from the <b>Slipway</b> app (or paste the link <code>slipway-dashboard</code> printed, it ends in <code>?t=…</code>) to comment, approve and run tickets.</span>
        <label class="sr-only" for="unlock-link">Launch link</label>
        <InputText id="unlock-link" v-model="link" class="w-80" size="small" placeholder="http://127.0.0.1:4370/?t=…" @keydown.enter="unlock" />
        <Button size="small" label="Unlock" @click="unlock" />
      </div>
    </Message>
  </div>
</template>
