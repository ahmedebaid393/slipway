#!/usr/bin/env node
// slipway-dashboard --dev: run slipway-ui and restart immediately whenever any code in the slipway repo changes.
// - Rebuilds the page (dashboard/ui, Vue + PrimeVue) with `vite build --watch`; the finished build lands in dashboard/dist,
//   which restarts the server like any other change, so the open page reloads itself with the new UI.
// - Watches the slipway repo (ignoring .git, node_modules, test/, *.test.mjs, docs/, dashboard/ui, dotfiles and backups).
// - Restarts when no slipway-ui run is going (right away when idle; the page shows "restart pending" meanwhile). A run
//   is never cut off by a code change; after 20 minutes it is stopped anyway. Open terminals do end on a restart.
// - The link stays the same (the token is in ~/.slipway/.ui-token), and the open page reloads itself when its own code
//   changed, so you don't have to do anything.
// - If the new code doesn't start (a syntax error), it says so and waits for the next change.
import { fork, spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const HERE = path.dirname(new URL(import.meta.url).pathname);
const ROOT = path.dirname(HERE);
const args = process.argv.slice(2).filter((a) => a !== '--dev');
// ui/ is rebuilt by vite (its result, dist/, is what restarts us); the vite and tailwind configs are picked up by the next build
const IGNORE = /(^|\/)(\.git|node_modules|test|docs)(\/|$)|^dashboard\/ui(\/|$)|\.test\.mjs$|(^|\/)\.|~$/;
const IDLE_WAIT_MIN = 20; // how long a restart waits for a running agent before it gives up
let child = null; let restarts = 0; let timer = null; let restarting = false; let again = false;

function startServer() {
  child = fork(path.join(HERE, 'server.mjs'), args, { execArgv: ['--disable-warning=ExperimentalWarning'], env: { ...process.env, ...(restarts ? { SLIPWAY_UI_RESTARTED: '1' } : {}) } });
  const me = child;
  me.on('exit', (code, signal) => {
    if (child !== me) return; // replaced on purpose
    child = null;
    if (signal !== 'SIGTERM') console.log(`slipway-ui: stopped (${signal || `exit ${code}`}); waiting for the next code change to start again`);
  });
}

async function restart() {
  if (restarting) { again = true; return; }
  restarting = true;
  try {
    do {
      again = false;
      restarts += 1;
      const old = child; child = null;
      if (old) await new Promise((r) => {
        let done = false; let hard = null;
        const finish = () => { if (!done) { done = true; clearTimeout(soft); clearTimeout(hard); r(); } };
        old.once('exit', finish);
        // SIGUSR2: the server restarts as soon as no slipway-ui run is going (at once when idle), after freeing its locks
        old.kill('SIGUSR2');
        const soft = setTimeout(() => {
          console.log('slipway-ui --dev: a run has been going for ' + IDLE_WAIT_MIN + ' minutes; stopping the server anyway');
          old.kill('SIGTERM');
          hard = setTimeout(() => { try { old.kill('SIGKILL'); } catch { /* gone */ } setTimeout(finish, 500); }, 8000);
        }, IDLE_WAIT_MIN * 60e3);
      });
      startServer();
    } while (again);
  } finally {
    restarting = false;
  }
}

fs.watch(ROOT, { recursive: true }, (_event, file) => {
  if (!file || IGNORE.test(file)) return;
  clearTimeout(timer);
  timer = setTimeout(restart, 400); // one restart for a burst of saves
});
// the page: one build first (so the server starts with a page), then rebuild on every change under dashboard/ui
const viteBin = path.join(HERE, 'node_modules/.bin/vite');
const builder = fs.existsSync(viteBin) ? spawn(viteBin, ['build', '--watch', '--logLevel', 'warn'], { cwd: HERE, stdio: 'inherit' }) : null;
if (!builder) console.log('slipway-ui --dev: vite is not installed (run npm ci in dashboard/): serving the last build');
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { child?.kill('SIGTERM'); builder?.kill('SIGTERM'); process.exit(0); });
process.on('exit', () => builder?.kill('SIGTERM'));
console.log('slipway-ui --dev: restarts immediately when any slipway code changes');
startServer();
