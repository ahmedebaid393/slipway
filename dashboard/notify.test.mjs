// Run: node --test dashboard/*.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { diff, lines } from './notify.mjs';

const tk = (key, ...items) => ({ key, attention: items.map(([level, title]) => ({ level, title })) });

test('the first pass only takes stock; later passes notify what is new and needs you', () => {
  const a = [tk('PROJ-1', ['you', 'The intent is ready for your review'], ['others', 'Waiting for a teammate'])];
  const first = diff(null, a);
  assert.deepEqual(first.fresh, []);
  assert.deepEqual(diff(first.ids, a).fresh, [], 'nothing new');
  const b = [tk('PROJ-1', ['you', 'The intent is ready for your review']), tk('PROJ-2', ['blocked', 'Stopped in slipway-ui'], ['warn', 'a check failed'])];
  assert.deepEqual(diff(first.ids, b).fresh.map((i) => i.id), ['PROJ-2|Stopped in slipway-ui']);
});

test('at most three notifications per pass, then a summary', () => {
  const out = lines(Array.from({ length: 5 }, (_, i) => ({ key: `PROJ-${i}`, title: `thing ${i}` })));
  assert.equal(out.length, 4);
  assert.deepEqual(out[3], { title: 'slipway-ui', text: 'and 2 more things need you' });
  assert.equal(out[0].title, 'slipway-ui · PROJ-0');
});
