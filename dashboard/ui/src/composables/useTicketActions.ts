// What you can do to one ticket: the single primary action for where it stands, and the secondary actions
// (the "More" menu). Everything that can't be undone asks first.
import { computed, type Ref } from 'vue';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { allPrs, blockedText } from '@/lib/format';
import type { Ticket } from '@/types';

export interface PrimaryAction { label: string; to?: string; run?: () => void }
export interface MenuAction { name: string; label: string; disabled?: boolean }

export function useTicketActions(ticketRef: Ref<Ticket | null>) {
  const s = useSessionStore();
  const ui = useUiStore();

  const t = () => ticketRef.value!;
  const mergeTarget = computed(() => ticketRef.value?.mergeTarget || 'main');
  const run = computed(() => ticketRef.value?.control?.run);
  const running = computed(() => run.value?.status === 'running');
  const stopped = computed(() => !!ticketRef.value?.control?.stopped);
  const done = computed(() => !!(ticketRef.value?.finished || ticketRef.value?.stage === 'merged'));
  const working = computed(() => running.value || run.value?.status === 'waiting' || (ticketRef.value?.agents || []).some((a) => a.status === 'running'));
  const waitingGate = computed(() => {
    const x = ticketRef.value;
    return x?.review?.docs?.find((d) => x.review?.gates?.[d.gate]?.waiting) || null;
  });
  const asking = computed(() => (run.value?.pending?.length || 0) > 0 || run.value?.status === 'waiting');
  const mainReady = computed(() => (ticketRef.value?.attention || []).some((i) => i.run === 'merge'));
  const threads = computed(() => !!ticketRef.value && allPrs(ticketRef.value).some((p) => (p.openThreads || 0) - (p.answeredThreads || 0) > 0 || p.reviewDecision === 'CHANGES_REQUESTED'));
  const inReview = computed(() => ticketRef.value?.stage === 'in-review' && !ticketRef.value?.sandbox);

  // blocked by a round limit: the user may allow one more round (written to a file no agent can write)
  const roundLimit = computed(() => blockedText(ticketRef.value?.blocked).match(/^round limit: (review|fixReview|ci|conflict)/)?.[1] || null);
  // a terminal session holds the ticket: slipway-ui can't start a run until it ends, unless you take over
  const lockedElsewhere = computed(() => {
    const l = ticketRef.value?.lock;
    return l && !l.stale && String(l.owner).startsWith('term:') ? l : null;
  });

  async function allowAndContinue() {
    if (roundLimit.value && await s.allowRound(t().key, roundLimit.value)) s.runOp(t().key, 'unblock');
  }
  async function takeOver() {
    const l = lockedElsewhere.value;
    if (!l) return;
    const ok = await ui.confirm({
      title: `Take over ${t().key}?`,
      message: `A terminal session (${l.owner}) has held this ticket since ${l.startedAt} (${l.what}). If it is still working, two sessions would change the same branch and files. Take over only when you know it has finished or is stuck.`,
      confirmText: 'Take over',
      destructive: true,
    });
    if (ok) s.takeOverLock(t().key);
  }
  async function merge() {
    const mains = allPrs(t()).filter((p) => p.base === mergeTarget.value).map((p) => `${p.repo} #${p.number}`).join(', ');
    const others = (t().targets || []).filter((b) => b !== mergeTarget.value);
    const ok = await ui.confirm({
      title: `Merge the PR of ${t().key} into ${mergeTarget.value}?`,
      message: `${mains ? `${mains}. ` : ''}slipway-merge.sh checks again first: ${t().requireApproval === false ? 'no changes requested' : 'a teammate approved'}, every check is green, no open threads. Only the PR to ${mergeTarget.value} is squash-merged${others.length ? `; the PRs to ${others.join(', ')} stay yours` : ''}. A merge can't be undone from here.`,
      confirmText: 'Merge',
    });
    if (ok) s.runOp(t().key, 'start', 'merge');
  }
  async function stop() {
    const ok = await ui.confirm({
      title: `Stop ${t().key}?`,
      message: 'Its slipway-ui run ends and its headless agents are ended. Until you resume, the guard denies every action for this ticket only; other tickets and your own sessions keep working. Nothing already committed or pushed is undone.',
      confirmText: `Stop ${t().key}`,
      destructive: true,
    });
    if (ok) s.runOp(t().key, 'stop');
  }

  // the one button that is the next thing to do (null: nothing for you to press, the page says why)
  const primary = computed<PrimaryAction | null>(() => {
    const x = ticketRef.value;
    if (!x) return null;
    if (stopped.value) return { label: 'Resume', run: () => s.runOp(x.key, 'resume') };
    if (waitingGate.value) return { label: `Review ${waitingGate.value.label}`, to: `/${x.key}/review/${waitingGate.value.doc}` };
    if (asking.value || working.value || done.value) return null;
    if (x.blocked && !x.sandbox && roundLimit.value) return { label: 'Allow one more round & continue', run: allowAndContinue };
    if (x.blocked && !x.sandbox) return { label: 'Unblock & continue', run: () => s.runOp(x.key, 'unblock') };
    if (inReview.value && mainReady.value) return { label: `Merge into ${mergeTarget.value}`, run: merge };
    if (inReview.value && threads.value) return { label: 'Fix review threads', run: () => s.runOp(x.key, 'start', 'fix-review') };
    // in team review the workflow only waits for GitHub: Continue would just report the status
    if (inReview.value) return null;
    return { label: run.value ? 'Continue' : 'Start', run: () => s.runOp(x.key, 'start') };
  });

  const menu = computed<MenuAction[]>(() => {
    const x = ticketRef.value;
    if (!x) return [];
    const busy = stopped.value || running.value;
    const items: MenuAction[] = [{ name: 'models', label: 'Runtime and models…', disabled: running.value || !s.canWrite }];
    if (inReview.value) {
      items.push({ name: 'fix-review', label: 'Fix review threads', disabled: busy || !threads.value || !s.canWrite });
      items.push(x.control?.watch
        ? { name: 'watch-stop', label: 'Stop watching the PRs', disabled: busy || !s.canWrite }
        : { name: 'watch', label: 'Watch the PRs', disabled: busy || !!x.watch?.cron || !s.canWrite });
    }
    for (const [repo, w] of Object.entries(x.work || {})) if (w.worktree) items.push({ name: `wt:${repo}`, label: `Open ${repo} in Cursor`, disabled: !s.canWrite });
    items.push({ name: 'folder', label: 'Open ticket files in Cursor', disabled: !s.canWrite });
    if (lockedElsewhere.value) items.push({ name: 'takeover', label: 'Take over from the terminal session…', disabled: running.value || !s.canWrite });
    if (!stopped.value) items.push({ name: 'stop', label: 'Stop ticket…', disabled: !working.value || !s.canWrite });
    return items;
  });

  function onMenu(name: string) {
    const key = t().key;
    if (name === 'models') ui.models = { scope: 'ticket', key };
    else if (name === 'fix-review') s.runOp(key, 'start', 'fix-review');
    else if (name === 'watch') s.runOp(key, 'start', 'watch');
    else if (name === 'watch-stop') s.runOp(key, 'start', 'watch stop');
    else if (name === 'folder') s.openInCursor({ key, what: 'folder' });
    else if (name.startsWith('wt:')) s.openInCursor({ key, what: 'worktree', repo: name.slice(3) });
    else if (name === 'stop') stop();
    else if (name === 'takeover') takeOver();
  }

  return { primary, menu, onMenu, merge, stop, takeOver, lockedElsewhere, roundLimit, running, stopped, done, working, waitingGate, asking, mainReady, inReview, mergeTarget };
}
