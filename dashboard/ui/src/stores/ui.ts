// Shell-level dialogs (New ticket; Runtime and models, global or for one ticket), plus notifications and confirmations.
// PrimeVue's useToast()/useConfirm() only work inside a component's setup(), so App.vue registers them here once and
// everything else (polling, actions) calls notify()/confirm() on this store.
import { defineStore } from 'pinia';
import { ref } from 'vue';

export type NotifyKind = 'ok' | 'info' | 'warn' | 'error' | 'you';
export interface ConfirmOptions { title: string; message: string; confirmText: string; destructive?: boolean }
type Notifier = (text: string, kind: NotifyKind) => void;
type Confirmer = (o: ConfirmOptions) => Promise<boolean>;

export const useUiStore = defineStore('ui', () => {
  const newTicket = ref(false);
  const models = ref<{ scope: 'global' | 'ticket'; key?: string } | null>(null);

  let notifier: Notifier = () => {};
  let confirmer: Confirmer = async () => false;
  const register = (n: Notifier, c: Confirmer) => { notifier = n; confirmer = c; };
  const notify = (text: string, kind: NotifyKind = 'info') => notifier(text, kind);
  const fail = (e: unknown) => notify(e instanceof Error ? e.message : String(e), 'error');
  const confirm = (o: ConfirmOptions) => confirmer(o);

  return { newTicket, models, register, notify, fail, confirm };
});
