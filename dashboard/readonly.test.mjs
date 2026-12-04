// Run: node --test dashboard/*.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readOnlyShell as ro } from './readonly.mjs';

test('reading code and the ticket files needs no card', () => {
  for (const c of [
    'git -C /r show origin/main:src/a.ts | grep -n "x" | head -20',
    'R=/Users/me/api; git -C $R ls-tree -r --name-only origin/main | grep -E "a|b"; git -C $R grep -ln "PATH_METADATA\\|METHOD" origin/main -- apps libs | head',
    'R=/r; git -C $R grep -l -E "x" origin/main -- \'docs/architecture/*.json\'; echo ---; git -C $R grep -n -E "\\"label\\"[^\\n]*GET" origin/main -- \'docs/*.json\' | cut -c1-200',
    'git -C /r log --oneline -5 2>/dev/null',
    'cd /Users/me/web && git fetch -q origin main && git show origin/main:src/a.ts | wc -l',
    'cat ~/.slipway/PROJ-1234/state.json 2>/dev/null || echo "NO_STATE"; cat ~/.claude/slipway.json',
    'mkdir -p ~/.slipway/PROJ-1234 && ls ~/.slipway/PROJ-1234 && tail -5 ~/.slipway/PROJ-1234/log.md',
    'git show origin/main:a.ts | sed -n 1,215p; echo -----',
    "R=/r; git -C $R show origin/main:a.ts | sed -n '1,40p;395,420p'",
    'date -u +%Y-%m-%dT%H:%M:%SZ',
    'R=/r; git -C $R show origin/main:a.ts | head -250 | tail -30; echo SEP; for f in core/a.ts legacy/b.ts; do git -C $R show origin/main:$f | wc -l; done',
    "R=/Users/me/api; F=apps/api/src/modules/orders/controllers; git -C $R show origin/main:$F/order.controller.ts | sed -n '1,20p;360,425p'; echo ---; git -C $R show origin/main:$F/invoice.controller.ts | sed -n '1,12p;210,245p'",
  ]) assert.equal(ro(c), true, c);
  assert.equal(ro('echo "2026-12-01T09:15:59Z watch-tick: skipped, previous tick busy" >> ~/.slipway/PROJ-1235/log.md', 'PROJ-1235'), true);
});

test('a log line only goes to the run\'s own ticket log, and loops only over literal words', () => {
  assert.equal(ro('echo "x" >> ~/.slipway/PROJ-1/log.md', 'PROJ-2'), false);
  assert.equal(ro('echo "x" >> ~/.slipway/PROJ-1/log.md'), false);
  assert.equal(ro('echo "$HOME" >> ~/.slipway/PROJ-1/log.md', 'PROJ-1'), false);
  assert.equal(ro('cat a >> ~/.slipway/PROJ-1/log.md', 'PROJ-1'), false);
  assert.equal(ro('echo x >> ~/.slipway/PROJ-1/log.md >> /tmp/y', 'PROJ-1'), false);
  assert.equal(ro('for f in $(ls); do cat $f; done'), false);
  assert.equal(ro('for f in ~/.ssh/id_rsa; do cat $f; done'), false);
  assert.equal(ro('for f in a b; do cat $g; done'), false);
  assert.equal(ro('git -C /r show origin/main:$HOME'), false);
});

test('anything that could write, run other code, read secrets or expand unknown values still asks', () => {
  for (const c of [
    'git -C /r show HEAD > /tmp/x',
    'git -C /r log --output=/tmp/x',
    'git -C /r grep -Ovim x',
    'git -C /r fetch origin feature',
    'git -C /r push',
    'git -c core.pager=sh -C /r log',
    'git -C $X show HEAD',
    'git -C /r show $(whoami)',
    'git -C /r show `whoami`',
    'grep x $HOME/.bashrc',
    'cat ~/.ssh/id_rsa',
    'cat ~/.slipway/.ui-token',
    'cat .env',
    'echo a & rm -rf /',
    'sort -o /tmp/x a',
    'uniq a b',
    "sed -n '1p;w /tmp/x' a",
    'sed -i s/a/b/ f',
    'date -s 2020',
    'mkdir -p /tmp/x',
    'cd ~/.slipway/PROJ-1 && cat > state.json <<EOF',
    'for f in a b; do python3 $f; done',
    'python3 -c "print(1)"',
    'R=$(pwd); git -C $R show HEAD',
    'git -C /r show "unterminated',
    '',
  ]) assert.equal(ro(c), false, c);
});
