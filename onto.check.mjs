// Checks the town's ontology: the briefs, R-MONEY's move to the proof lane, and Auto Ontology's facts. Run: node site/onto.check.mjs
import assert from 'node:assert/strict';
import { PRESETS, brief, keywordLane, createFactory } from './sim.js';

const ended = it => ['done', 'failed', 'closed'].includes(it.state) || it.state === 'wait';
const run = (f, it) => { for (let i = 0; i < 4000 && !ended(it); i++) f.tick(0.25); return it; };
const sure = { verify: 0, ci: true, smoke: true };

// A brief names the concepts on the map whose names the issue uses.
assert.deepEqual(brief('Approval before big discounts go out on Sales Orders. Above 10% needs a Sales Manager'),
  ['Entity:Sales Order', 'Field:Sales Order.additional_discount_percentage', 'Role:Sales Manager']);
assert.deepEqual(brief('Show the sprinkler catalog in two columns'), []);

// Every agent call carries the brief.
let f = createFactory({ seed: 7, approver: true });
let it = run(f, f.file(PRESETS[0].title, PRESETS[0].body, { fate: sure }));
const calls = f.log.filter(l => l.item === it.id && l.kind === 'agent');
assert.ok(calls.length > 0);
for (const l of calls) assert.ok(l.text.includes('Brief: Sales Order, Sales Order.additional_discount_percentage, Sales Manager'), l.text);

// R-MONEY: the keyword rule sends this issue to the test lane, but the map knows the field is a percent,
// so the check rule moves the item to the proof lane at the end of verify, and plan starts again.
const copy = PRESETS.find(p => p.title.startsWith('Copy the customer group'));
assert.equal(keywordLane(copy.title, copy.body).lane, 'test');
it = run(f, f.file(copy.title, copy.body, { fate: sure }));
assert.ok(f.log.some(l => l.item === it.id && l.kind === 'check' && l.text.includes('R-MONEY')));
assert.deepEqual([it.lane, it.state, it.stage, it.why], ['proof', 'wait', 'decide', 'cards']);
assert.deepEqual(it.path, ['intake', 'route', 'plan', 'implement', 'verify', 'plan', 'decide']);
for (const c of it.cards) f.answer(it.id, c.id, 0);
assert.equal(run(f, it).state, 'done');
assert.ok(it.receipt.length >= 1);
// A test-lane change that writes no money or percent field stays in the test lane.
it = run(f, f.file('Fix the typo in the delivery note footer', '', { fate: sure }));
assert.deepEqual([it.state, it.lane], ['done', 'test']);

// Auto Ontology: a proposed term reaches the map only when a person certifies it.
f = createFactory({ seed: 1 });
const ask = 'Block orders above the customer credit limit';
assert.deepEqual(brief(ask, f.cedar), []);
const fact = v => f.facts.find(x => x.value === v);
assert.equal(fact('Credit Limit').status, 'proposed');
f.reject(fact('Order Header').key);
f.certify(fact('Credit Limit').key);
f.certify(fact('Customer').key);
assert.deepEqual([fact('Credit Limit').status, fact('Customer').status, fact('Order Header').status], ['certified', 'certified', 'rejected']);
assert.deepEqual(brief(ask, f.cedar), ['Entity:CUST_MSTR', 'Field:CUST_X.CREDIT_LMT']);
assert.ok(f.log.some(l => l.kind === 'certify') && f.log.some(l => l.kind === 'reject'));
// A fact that the value test or the vendored rules confirmed needs no decision, and a decision stands.
const join = f.facts.find(x => x.kind === 'join' && x.status === 'confirmed');
f.reject(join.key);
f.certify(fact('Order Header').key);
assert.deepEqual([join.status, fact('Order Header').status], ['confirmed', 'rejected']);
// Each factory starts from the harvest as it was committed.
assert.equal(createFactory({ seed: 1 }).facts.find(x => x.value === 'Customer').status, 'proposed');
assert.deepEqual(brief(ask, createFactory({ seed: 1 }).cedar), []);

// Cedar Ridge Mill runs on the SQL adapter's names. Its briefs find the legacy columns only through certified terms,
// and a brief is built for each agent call, so a term certified mid-shift reaches the next call.
const mill = createFactory({ seed: 2, approver: true, app: 'cedar' });
assert.ok(mill.presets.length >= 3 && mill.presets.every(p => typeof p.title === 'string'));
it = run(mill, mill.file('Block orders above the customer credit limit', '', { fate: sure }));
assert.ok(mill.log.some(l => l.item === it.id && l.kind === 'agent' && l.text.endsWith('Brief: nothing on the map matches')));
mill.certify(mill.facts.find(x => x.value === 'Credit Limit').key);
for (const c of it.cards) mill.answer(it.id, c.id, 0);
run(mill, it);
assert.ok(mill.log.some(l => l.item === it.id && l.kind === 'agent' && l.text.endsWith('Brief: CUST_X.CREDIT_LMT')));
assert.deepEqual(createFactory({ seed: 2 }).onto, (await import('./sim.js')).ONTO);

console.log('onto check: ok');
