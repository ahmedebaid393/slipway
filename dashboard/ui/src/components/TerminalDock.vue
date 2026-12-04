<script setup lang="ts">
import { ref, watch, nextTick } from 'vue';
import { PhPlus, PhCaretDown, PhX, PhTerminal } from '@phosphor-icons/vue';
import { useTerminalStore, DOCK_BG } from '@/stores/terminals';

const terminal = useTerminalStore();
const host = ref<HTMLDivElement | null>(null);

// show the active tab's xterm element in the dock body
async function mountActive() {
  await nextTick();
  if (!host.value) return;
  const r = terminal.rawOf(terminal.activeUid);
  host.value.replaceChildren(...(r ? [r.el] : []));
  if (r && terminal.visible) requestAnimationFrame(() => { terminal.fitActive(); r.term.focus(); });
}
watch(() => [terminal.activeUid, terminal.visible, terminal.tabs.length], mountActive, { flush: 'post' });
watch(() => terminal.height, () => nextTick(terminal.fitActive));

function startResize(e: PointerEvent) {
  const y0 = e.clientY; const h0 = terminal.height;
  const move = (ev: PointerEvent) => terminal.setHeight(h0 + (y0 - ev.clientY));
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); terminal.setHeight(terminal.height, true); };
  window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
}
</script>

<template>
  <section v-show="terminal.visible && terminal.tabs.length" class="flex shrink-0 flex-col border-t border-slate-800" :style="{ height: `${terminal.height}px`, background: DOCK_BG }" aria-label="Terminals" data-dock>
    <div class="h-1 shrink-0 cursor-row-resize bg-slate-800 transition-colors hover:bg-primary" title="Drag to resize" @pointerdown="startResize" />
    <div class="flex shrink-0 items-center gap-1 border-b border-slate-800 bg-slate-900 px-2 py-1" role="tablist">
      <div
        v-for="t in terminal.tabs"
        :key="t.uid"
        role="tab"
        tabindex="0"
        :aria-selected="t.uid === terminal.activeUid"
        class="flex cursor-pointer items-center gap-1.5 rounded-md px-2 py-1 text-xs text-slate-300 transition-colors hover:bg-slate-800"
        :class="{ 'bg-slate-700 text-white': t.uid === terminal.activeUid, 'opacity-60': t.closed }"
        :title="t.cwd"
        @click="terminal.select(t.uid)"
        @keydown.enter="terminal.select(t.uid)"
      >
        <PhTerminal :size="14" /> {{ t.title }}
        <button type="button" class="rounded p-0.5 hover:bg-slate-600" :aria-label="`Close ${t.title}`" @click.stop="terminal.close(t.uid)"><PhX :size="12" /></button>
      </div>
      <span class="flex-1" />
      <button type="button" class="rounded-md p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white" aria-label="New terminal" title="New terminal" @click="terminal.open()"><PhPlus :size="16" /></button>
      <button type="button" class="rounded-md p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white" aria-label="Hide terminals" title="Hide (the shells keep running)" @click="terminal.hide()"><PhCaretDown :size="16" /></button>
    </div>
    <div ref="host" class="min-h-0 flex-1 p-2" />
  </section>
</template>
