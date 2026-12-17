// Checks the town's simulation: the keyword lane rule and the stage flow. Run: node site/sim.check.mjs
import assert from 'node:assert/strict';
import { STAGES, PRESETS, LEVELS, keywordLane, createFactory } from './sim.js';

// The keyword rule matches router/policy.py keyword_lane: human for a question title, proof for money or access words, test otherwise.
const lane = (t, b = '') => keywordLane(t, b).lane;
assert.equal(lane('Approval before big discounts go out on Sales Orders', 'Above 10% needs a Sales Manager'), 'proof');
assert.equal(lane('Fix the typo in the delivery note footer'), 'test');
assert.equal(lane('Who can see supplier prices?'), 'human');
assert.equal(lane('How the export button works'), 'human');
assert.equal(lane('Whose turn is the sweep'), 'test');
assert.equal(lane('Let warehouse staff reset their own passwords'), 'proof');
assert.equal(lane('Add a search box', 'It should match DISCOUNTS too'), 'proof');
assert.deepEqual(keywordLane('Round invoice totals to the nearest cent').money, ['invoice', 'totals', 'cent']);

const ended = it => ['done', 'failed', 'closed'].includes(it.state) || it.state === 'wait';
const run = (f, it) => { for (let i = 0; i < 4000 && !ended(it); i++) f.tick(0.25); return it; };
const sure = { verify: 0, ci: true, smoke: true };

// Test lane: decide is skipped, and the sandbox approver signs approve.
let f = createFactory({ seed: 7, approver: true });
let it = run(f, f.file('Fix the typo in the delivery note footer', '', { fate: sure }));
assert.equal(it.state, 'done');
assert.deepEqual(it.path, STAGES.filter(s => s !== 'decide'));
assert.ok(f.log.filter(l => l.item === it.id && l.kind === 'stage').length >= it.path.length);

// Proof lane: no code until every card has an answer, then a person approves the pull request.
f = createFactory({ seed: 7, approver: false });
it = run(f, f.file(PRESETS[0].title, PRESETS[0].body, { fate: sure }));
assert.deepEqual([it.state, it.stage, it.why], ['wait', 'decide', 'cards']);
assert.ok(it.cards.length >= 1);
for (let i = 0; i < 40; i++) f.tick(0.25);
assert.equal(it.stage, 'decide');
f.approve(it.id);
assert.equal(it.stage, 'decide', 'approve must not skip a waiting card');
for (const c of it.cards) f.answer(it.id, c.id, 0);
run(f, it);
assert.deepEqual([it.state, it.stage, it.why], ['wait', 'approve', 'approve']);
f.approve(it.id);
run(f, it);
assert.equal(it.state, 'done');
assert.deepEqual(it.path, STAGES);
assert.ok(it.receipt.length >= 1);

// Human lane: the item stops after route until a person sends it on.
it = run(f, f.file('Who can see supplier prices?', ''));
assert.deepEqual([it.state, it.stage, it.why], ['wait', 'route', 'human']);
f.sendOn(it.id, 'test');
assert.equal(it.lane, 'test');
run(f, it);
assert.equal(it.stage, 'approve');

// Verify: the fix agent gets up to three tries, then the item waits for a person.
f = createFactory({ seed: 3, approver: true });
it = run(f, f.file('Add a search box to the item list', '', { fate: { ...sure, verify: 2 } }));
assert.deepEqual([it.state, it.fixes], ['done', 2]);
it = run(f, f.file('Add a search box to the item list', '', { fate: { ...sure, verify: 4 } }));
assert.deepEqual([it.state, it.stage, it.why, it.fixes], ['wait', 'verify', 'failed', 3]);
f.resume(it.id);
assert.equal(run(f, it).state, 'done');

// CI failure waits for a person; a smoke failure brings back the last good release.
it = run(f, f.file('Show the sprinkler catalog in two columns', '', { fate: { ...sure, ci: false } }));
assert.deepEqual([it.stage, it.why], ['ci', 'failed']);
f.resume(it.id);
assert.equal(run(f, it).state, 'done');
it = run(f, f.file('Show the sprinkler catalog in two columns', '', { fate: { ...sure, smoke: false } }));
assert.deepEqual([it.state, it.stage], ['failed', 'smoke']);
assert.ok(f.log.some(l => l.item === it.id && l.kind === 'rollback'));

// STOP freezes the line.
f = createFactory({ seed: 1, approver: true });
it = f.file('Fix the typo in the delivery note footer', '', { fate: sure });
f.tick(0.5);
const before = JSON.stringify(it);
f.stopped = true;
for (let i = 0; i < 50; i++) f.tick(0.25);
assert.equal(JSON.stringify(it), before);
f.stopped = false;
assert.equal(run(f, it).state, 'done');

// Autopilot (the landing page's town) finishes every preset on its own.
f = createFactory({ seed: 9, auto: true });
for (const p of PRESETS) f.file(p.title, p.body);
for (let i = 0; i < 6000; i++) f.tick(0.25);
assert.ok(f.items.every(i => ['done', 'failed'].includes(i.state)), f.items.map(i => `${i.id} ${i.state} ${i.stage}`).join(', '));

// A level's stopAt parks each issue after that stage, so a level ends before the machines it has not shown yet.
f = createFactory({ seed: 4, stopAt: 'plan' });
it = run(f, f.file('Fix the typo in the delivery note footer', '', { fate: sure }));
assert.deepEqual([it.state, it.stage, it.path], ['parked', 'plan', ['intake', 'route', 'plan']]);
assert.ok(LEVELS[0].won(f) && !LEVELS[1].won(f), 'one test-lane issue with a brief wins level 1 but not level 2');

console.log('sim check: ok');
