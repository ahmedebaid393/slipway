<script setup lang="ts">
import { onMounted } from 'vue';
import Toast from 'primevue/toast';
import ConfirmDialog from 'primevue/confirmdialog';
import { useToast } from 'primevue/usetoast';
import { useConfirm } from 'primevue/useconfirm';
import TopBar from './components/TopBar.vue';
import TicketSidebar from './components/TicketSidebar.vue';
import UnlockBanner from './components/UnlockBanner.vue';
import TerminalDock from './components/TerminalDock.vue';
import ModelsModal from './components/ModelsModal.vue';
import NewTicketModal from './components/NewTicketModal.vue';
import { useSessionStore } from './stores/session';
import { useTerminalStore } from './stores/terminals';
import { useUiStore, type NotifyKind } from './stores/ui';

const toast = useToast();
const confirm = useConfirm();
const ui = useUiStore();
const session = useSessionStore();
const terminals = useTerminalStore();

const TOAST: Record<NotifyKind, { severity: 'success' | 'info' | 'warn' | 'error'; summary: string; life?: number }> = {
  ok: { severity: 'success', summary: 'Done', life: 3500 },
  info: { severity: 'info', summary: 'Note', life: 5000 },
  warn: { severity: 'warn', summary: 'Heads up', life: 6000 },
  you: { severity: 'warn', summary: 'Needs you', life: 8000 },
  error: { severity: 'error', summary: 'Something went wrong' },
};
ui.register(
  (text, kind) => toast.add({ ...TOAST[kind], detail: text }),
  (o) => new Promise<boolean>((resolve) => {
    confirm.require({
      header: o.title,
      message: o.message,
      acceptLabel: o.confirmText,
      rejectLabel: 'Cancel',
      acceptProps: { label: o.confirmText, severity: o.destructive ? 'danger' : undefined },
      rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
      accept: () => resolve(true),
      reject: () => resolve(false),
      onHide: () => resolve(false),
    });
  }),
);

onMounted(async () => {
  await session.start();
  terminals.init(session.canWrite);
});
</script>

<template>
  <div class="flex h-screen flex-col overflow-hidden">
    <TopBar />
    <UnlockBanner />
    <div class="flex min-h-0 flex-1">
      <TicketSidebar />
      <main class="min-w-0 flex-1 overflow-y-auto" data-main>
        <router-view />
      </main>
    </div>
    <TerminalDock />
  </div>
  <Toast position="bottom-right" />
  <ConfirmDialog class="w-[30rem] max-w-[95vw]" />
  <ModelsModal />
  <NewTicketModal />
</template>
