// sim.js: the town's factory as plain data, with no DOM, so `node site/sim.check.mjs` can test it.
// Stage names and order, the lanes and the keyword rule follow ontofactory's docs and router. Timings and odds are made up.
import { mulberry } from './engine/lib.js';

export const STAGES = ['intake', 'route', 'plan', 'decide', 'implement', 'verify', 'pr', 'ci', 'approve', 'merge', 'deploy', 'smoke'];
export const TRAVEL = 1.4; // seconds an issue takes to move from one stage to the next
export const TIME = { intake: 1, route: 1.6, plan: 2.4, decide: 1, implement: 2.8, verify: 2.2, pr: 1.2, ci: 2, approve: 1, merge: 1.2, deploy: 1.6, smoke: 1.6 };
const FIX_TRIES = 3;
export const WHY = { cards: 'Its decision cards need an answer.', approve: 'Its pull request needs an approval.', human: 'A person decides first.', failed: 'The stage failed.' };

// The keyword rule from router/features.py and policy.keyword_lane (backend "rule", the lean factory's router):
// human for a title phrased as a question, proof when money or access words match, test otherwise.
const set = s => new Set(s.trim().split(/\s+/));
const MONEY = set(`price prices pricing priced repricing discount discounts discounted invoice invoices invoiced
  invoicing payment payments pay paid payout payouts refund refunds refunded tax taxes taxed vat
  gst currency currencies fx credit credits debit ledger gl journal payroll salary salaries wage
  wages commission commissions rebate rebates margin margins cost costs costing billing billed bill
  bills charge charged charges chargeback chargebacks fee fees amount amounts total totals subtotal
  rounding rounded budget budgets revenue coupon coupons loyalty money cent cents dollar dollars usd
  eur gbp finance financial accounting receivable receivables payable payables valuation surcharge
  markup overcharged undercharged checkout quote quotes quotation tariff tariffs deposit deposits
  balance balances outstanding reconciliation settlement settlements penalty penalties`);
const ACCESS = set(`permission permissions permitted role roles access accessible acl rbac privilege privileges
  privileged admin admins administrator authorization authorize authorized unauthorized
  authentication authenticate authenticated auth oauth sso saml login logins logout password
  passwords token tokens mfa 2fa otp approval approvals approve approved approver approvers grant
  granted grants revoke revoked scope scopes impersonate impersonation share sharing shared
  visibility visible restricted restrict session sessions credential credentials secret secrets
  allowlist denylist denied forbidden 401 403 owner ownership superuser sudo leak leaked pii gdpr
  offboarding deactivate deactivated lockout`);
const OPENERS = set('how what why where which who when is are can could should does do');
const words = s => String(s).toLowerCase().match(/[a-z0-9]+/g) || [];

export function keywordLane(title, body = '') {
  const ws = [...words(title), ...words(body)], hits = S => [...new Set(ws.filter(w => S.has(w)))];
  const money = hits(MONEY), access = hits(ACCESS), question = String(title).includes('?') || OPENERS.has(words(title)[0]);
  return { lane: question ? 'human' : money.length || access.length ? 'proof' : 'test', money, access, question };
}

// The town's map of Larkspur: a small slice of what `ontofactory ontology build` reads from the app's declarations.
// Ids use the ontology's cls:key form. names are the phrases a brief matches, label first. The real brief comes from
// concepts_for_text, which scores labels, field names and synonyms; this town only matches whole phrases.
export const ONTO = [
  { id: 'Entity:Sales Order', names: ['sales order'] },
  { id: 'Entity:Sales Invoice', names: ['sales invoice', 'invoice'] },
  { id: 'Entity:Customer', names: ['customer'] },
  { id: 'Entity:Customer Group', names: ['customer group'] },
  { id: 'Entity:Item', names: ['item'] },
  { id: 'Entity:Delivery Note', names: ['delivery note'] },
  { id: 'Entity:Price List', names: ['price list'] },
  { id: 'Entity:Supplier', names: ['supplier'] },
  { id: 'Entity:User', names: ['user', 'password'] },
  { id: 'Field:Sales Order.additional_discount_percentage', semtype: 'percent', names: ['additional discount percentage', 'discount', 'percentage'] },
  { id: 'Field:Sales Invoice.rounded_total', semtype: 'money', names: ['rounded total', 'total'] },
  { id: 'Field:Item Price.price_list_rate', semtype: 'money', names: ['price list rate'] },
  { id: 'Role:Sales Manager', names: ['sales manager', 'manager'] },
  { id: 'Role:Stock User', names: ['stock user', 'warehouse staff'] },
];
const fold = w => w.length > 3 && w.endsWith('s') && !w.endsWith('ss') ? w.slice(0, -1) : w;
export function brief(text, onto = ONTO) {
  const ws = new Set(words(text).map(fold));
  return onto.filter(c => c.names.some(n => words(n).every(w => ws.has(fold(w))))).slice(0, 6).map(c => c.id);
}
export const label = id => id.slice(id.indexOf(':') + 1);
const semOf = id => ONTO.find(c => c.id === id)?.semtype;

// Auto Ontology's facts from the harvest in ontofactory's tests: Cedar Ridge, a fictitious order database
// (tests/fixtures/cedar_ridge/repo/.ontofactory/inferred/autoontology.json). Ten of its 73 facts, as harvested.
// CEDAR holds the names the SQL adapter reads from the catalog. A certified term adds its own name.
export const CEDAR = [
  { id: 'Entity:CUST_MSTR', names: ['cust mstr'] },
  { id: 'Entity:ORD_HDR', names: ['ord hdr'] },
  { id: 'Entity:PROMO', names: ['promo'] },
  { id: 'Field:CUST_X.CREDIT_LMT', names: ['credit lmt'] },
  { id: 'Field:PROMO.DISC_PCT', names: ['disc pct'] },
  { id: 'Field:CUST_MSTR.EMAIL_ADDR', names: ['email addr'] },
];
export const FACTS = [
  { key: 'term|Entity:CUST_MSTR|Customer', kind: 'term', target: 'Entity:CUST_MSTR', value: 'Customer', status: 'proposed' },
  { key: 'term|Entity:ORD_HDR|Order Header', kind: 'term', target: 'Entity:ORD_HDR', value: 'Order Header', status: 'proposed' },
  { key: 'term|Field:CUST_X.CREDIT_LMT|Credit Limit', kind: 'term', target: 'Field:CUST_X.CREDIT_LMT', value: 'Credit Limit', status: 'proposed' },
  { key: 'term|Field:PROMO.DISC_PCT|Discount Percentage', kind: 'term', target: 'Field:PROMO.DISC_PCT', value: 'Discount Percentage', status: 'proposed' },
  { key: 'term|Field:CUST_MSTR.EMAIL_ADDR|Email Address', kind: 'term', target: 'Field:CUST_MSTR.EMAIL_ADDR', value: 'Email Address', status: 'proposed' },
  { key: 'term|Entity:PROMO|Promotion', kind: 'term', target: 'Entity:PROMO', value: 'Promotion', status: 'proposed' },
  { key: 'pii|Field:CUST_MSTR.EMAIL_ADDR|email_address', kind: 'pii', target: 'Field:CUST_MSTR.EMAIL_ADDR', value: 'email_address', status: 'proposed',
    why: 'Proposed by the model at confidence 1.0.' },
  { key: 'join|Field:ORD_HDR.APPR_BY|Field:EMP.EMP_ID', kind: 'join', target: 'Field:ORD_HDR.APPR_BY', value: 'Field:EMP.EMP_ID', status: 'proposed',
    why: 'Containment 1.0 over 368 joined rows, but one side holds only 3 distinct values. The value test needs 5.' },
  { key: 'join|Field:ORD_LN.ORD_NO|Field:ORD_HDR.ORD_NO', kind: 'join', target: 'Field:ORD_LN.ORD_NO', value: 'Field:ORD_HDR.ORD_NO', status: 'confirmed',
    why: 'Passed the value test: containment 1.0 over 1,200 joined rows, 400 distinct values on each side.' },
  { key: 'pii|Field:CUST_MSTR.TAX_ID|government_id', kind: 'pii', target: 'Field:CUST_MSTR.TAX_ID', value: 'government_id', status: 'confirmed',
    why: 'Decided by the vendored rules at confidence 0.99.' },
];

// Issues the player can file. Larkspur Field Supply Co. is a fictitious firm. The first one is the README quickstart,
// and its card is D1 from larkspur-erp specs/LFS-1/decision-cards.md, shortened.
export const PRESETS = [
  { title: 'Approval before big discounts go out on Sales Orders', body: 'Above 10% needs a Sales Manager',
    cards: [{ id: 'D1', q: 'What happens when an approved order is changed afterwards?', rec: 0, options: [
      'The approval lapses when prices, quantities, items, customer or currency change. Text edits keep it.',
      'Any saved edit needs a new approval.',
      'The approval stands while the discount stays in the approved tier.'] }] },
  { title: 'Fix the typo in the delivery note footer', body: '"Recieved" should read "Received".' },
  { title: 'Who can see supplier prices?', body: 'Sales staff ask for it. Purchasing says no.' },
  { title: 'Round invoice totals to the nearest cent', body: 'The PDF shows four decimals.',
    cards: [{ id: 'D1', q: 'Round each line, or only the invoice total?', rec: 0, options: [
      'Round each line, then add the lines up.', 'Round only the total.', 'Keep four decimals and round on the PDF only.'] }] },
  { title: 'Let warehouse staff reset their own passwords', body: 'Today an admin has to do it.',
    cards: [{ id: 'D1', q: 'What proves that the person asking is the account owner?', rec: 0, options: [
      'A code sent to their work email.', 'A manager confirms it.', 'Their old password.'] }] },
  { title: 'Show the sprinkler catalog in two columns', body: 'The single column is long on a laptop.' },
  { title: 'Add a search box to the item list', body: 'Search by item code and name.' },
  { title: 'Should we drop the old price list?', body: 'Nobody has used it since spring.' },
  { title: "Copy the customer group's percentage onto new Sales Orders", body: 'Each customer group already has one. Clerks type it in by hand today.',
    cards: [{ id: 'D1', q: 'A copied percentage is above 10%. Who has to approve the order?', rec: 0, options: [
      'A Sales Manager, as for a percentage a clerk types in.', 'Nobody, because the customer group already set it.', 'A Sales Manager, but only when a clerk edits the copied value.'] }] },
];
// Cedar Ridge Mill's issues use business words. The SQL adapter knows only the legacy names, so these briefs
// stay empty until a person certifies the terms that Auto Ontology proposed.
export const CEDAR_PRESETS = [
  { title: "Block orders above the customer's credit limit", body: 'A clerk can still save an order over the limit.',
    cards: [{ id: 'D1', q: 'An order goes over the limit when a line is added later. What happens?', rec: 0, options: [
      'The order is blocked until a manager raises the limit.', 'The new line is refused, and the order stands.', 'The order goes through with a warning.'] }] },
  { title: 'Show the promotion name on the order header', body: 'Clerks look it up by its code today.' },
  { title: 'Mask the customer email address in exports', body: 'Support staff export these lists every week.' },
  { title: 'Apply the discount percentage before tax', body: 'Totals come out a cent off on some orders.' },
];
const GENERIC_CARD = { id: 'D1', q: 'The issue leaves a case open. What should the code do when it is unsure?', rec: 0,
  options: ['Refuse, and ask a person.', 'Allow it, and log it.', 'Apply the stricter rule.'] };

// The tutorial. Each level teaches one decision and shows only the stages it needs. An issue parks after the stopAt
// stage, so a level ends before the stages it has not shown yet.
const SHOW1 = ['intake', 'plan'], SHOW2 = [...SHOW1, 'route', 'office'], SHOW3 = [...SHOW2, 'decide', 'implement', 'verify'], ALL = [...STAGES, 'office'];
const parkedWithBrief = f => f.items.some(i => i.state === 'parked' && i.stage === 'plan' && i.brief.length > 0);
export const LEVELS = [
  { id: 'brief', title: 'The brief', works: 'larkspur', show: SHOW1, stopAt: 'plan', goal: 'Write an issue the Map understands',
    intro: "I'm the Map of Larkspur's business: its orders, fields and roles. Click the outlined lot and write an issue. I'll pick out what it's about, and the plan agent gets that as its brief.",
    examples: ["Big discounts on Sales Orders need a Sales Manager's OK", 'Fix the typo in the delivery note footer', 'Add a search box to the item list'],
    done: 'The plan agent had its brief from the Map before any code existed. Every agent in the factory starts that way.',
    won: parkedWithBrief },
  { id: 'lanes', title: 'Three lanes', works: 'larkspur', show: SHOW2, stopAt: 'plan', goal: 'Send an issue down each lane',
    intro: 'Meet the router. It reads the issue, never the code, and picks one of three lanes. Send one issue down each.',
    examples: ['Fix the typo in the delivery note footer', 'Round invoice totals to the nearest cent', 'Who can see supplier prices?'],
    done: 'Money or access words take the proof lane. A question goes to a person first. Everything else takes the test lane.',
    won: f => ['test', 'proof', 'human'].every(l => f.items.some(i => i.lane && i.route.lane === l)) },
  { id: 'card', title: 'The card', works: 'larkspur', show: SHOW3, stopAt: 'verify', goal: 'Settle the case the issue left open',
    intro: "This issue says big discounts need a manager's OK. It doesn't say what happens when an approved order changes. A person settles that before any code is written.",
    done: 'Your answer went into the spec, the agents built to it, and verify passed with a receipt.',
    won: f => f.items.some(i => i.state === 'parked' && i.stage === 'verify' && i.cards.length > 0) },
  { id: 'ship', title: 'Ship it', works: 'larkspur', show: ALL, stopAt: null, goal: 'Approve the pull request and ship it',
    intro: 'Your discount change passed verify. Next it becomes a pull request, CI runs, and a person approves it. Then it merges, deploys and meets the smoke test.',
    done: 'White smoke. The smoke test passed, and the change shipped.',
    won: f => f.items.some(i => i.state === 'done') },
  { id: 'auto', title: 'Auto Ontology', works: 'cedar', show: ALL, stopAt: 'plan', goal: 'Get the credit limit issue a brief',
    intro: 'Next door, Cedar Ridge Mill runs an old order database. Its Map knows only column names like CREDIT_LMT, so business words find nothing. NVIDIA Auto Ontology proposed some. Open the Map and certify the right ones.',
    examples: CEDAR_PRESETS.slice(0, 3).map(p => p.title),
    done: 'Auto Ontology proposed the words, you certified them, and the plan agent got a brief from a database that had none.',
    won: parkedWithBrief },
];

export function createFactory({ seed = 1, approver = false, auto = false, app = 'larkspur', stopAt = null } = {}) {
  const rnd = mulberry(seed);
  const f = { items: [], log: [], stopped: false, approver, auto, stopAt, spend: 0, t: 0,
    facts: FACTS.map(x => ({ ...x })), cedar: CEDAR.map(c => ({ ...c, names: [...c.names] })) };
  f.app = app; f.onto = app === 'cedar' ? f.cedar : ONTO; f.presets = app === 'cedar' ? CEDAR_PRESETS : PRESETS;
  const note = (it, kind, text) => f.log.push({ t: f.t, item: it.id, kind, text: `${it.id} ${text}` });
  const byId = id => f.items.find(i => i.id === id);
  const who = () => f.auto ? 'the simulated approver' : 'you';
  const agent = (it, what) => { it.brief = brief(`${it.title} ${it.body}`, f.onto); const usd = Math.round((2 + rnd() * 6) * 100) / 100; f.spend += usd; it.spend += usd; note(it, 'agent', `${what}: agent call, ${usd.toFixed(2)} USD. Brief: ${it.brief.map(label).join(', ') || 'nothing on the map matches'}`); };
  const work = it => { it.state = 'work'; it.why = null; it.timer = TIME[it.stage]; };
  const hold = (it, why) => { it.state = 'wait'; it.why = why; it.wait = 0; note(it, 'wait', `waits at ${it.stage}. ${WHY[why]}`); };
  const go = (it, next) => {
    if (it.stage === f.stopAt) { it.state = 'parked'; it.why = null; return note(it, 'park', `parks at ${it.stage}, the end of this level`); }
    it.state = 'travel'; it.why = null; it.from = it.stage; it.next = next; it.timer = TRAVEL;
  };

  f.file = (title, body = '', { fate } = {}) => {
    const r = rnd(), n = f.items.length + 1;
    const it = { id: `#${n}`, n, title, body, route: keywordLane(title, body), brief: brief(`${title} ${body}`, f.onto), lane: null, stage: 'intake', from: null, next: null,
      state: 'work', why: null, timer: TIME.intake, wait: 0, path: ['intake'], tries: 0, fixes: 0, cards: [], receipt: [], spend: 0,
      fate: { verify: r < .62 ? 0 : r < .82 ? 1 : r < .93 ? 2 : 4, ci: rnd() > .07, smoke: rnd() > .1, ...fate } };
    f.items.push(it);
    note(it, 'file', `filed: "${title}" with the factory:go label`);
    note(it, 'stage', 'intake');
    return it;
  };

  const finish = it => {
    const s = it.stage, proof = it.lane === 'proof';
    if (s === 'intake') return go(it, 'route');
    if (s === 'route') {
      const r = it.route, why = r.question ? 'a question title' : [...r.money, ...r.access].join(', ') || 'no money or access words';
      it.lane = r.lane; note(it, 'route', `lane ${r.lane}, set by keyword (${why})`);
      return r.lane === 'human' ? hold(it, 'human') : go(it, 'plan');
    }
    if (s === 'plan') {
      agent(it, 'plan');
      if (!proof) return go(it, 'implement');
      const bank = f.presets.find(p => p.title === it.title)?.cards || [GENERIC_CARD];
      it.cards = bank.map(c => ({ ...c, answer: null }));
      note(it, 'plan', `wrote the spec, ${it.cards.length} decision card${it.cards.length > 1 ? 's' : ''} and frozen checks`);
      return go(it, 'decide');
    }
    if (s === 'decide') {
      if (it.cards.some(c => c.answer === null)) return hold(it, 'cards');
      note(it, 'freeze', 'spec frozen in approved.sha256');
      return go(it, 'implement');
    }
    if (s === 'implement') { agent(it, 'implement'); return go(it, 'verify'); }
    if (s === 'verify') {
      if (it.fate.verify > 0) {
        it.fate.verify--;
        if (it.tries >= FIX_TRIES) return hold(it, 'failed');
        it.tries++; it.fixes++; agent(it, `fix try ${it.tries} of ${FIX_TRIES}`); return work(it);
      }
      // The check rules end verify. This town runs them in block mode, so R-MONEY acts when a test-lane change
      // writes a field that the map types as money or percent.
      const field = !proof && it.brief.find(id => ['money', 'percent'].includes(semOf(id)));
      if (field) {
        note(it, 'check', `R-MONEY acted in the test lane: the change writes ${label(field)}, a ${semOf(field)} field. The item moves to the proof lane`);
        it.lane = 'proof'; return go(it, 'plan');
      }
      it.receipt = proof ? Array.from({ length: 3 + Math.floor(rnd() * 3) }, (_, i) => {
        const r = rnd(); return { id: `R${i + 1}`, label: r < .7 ? 'proved' : r < .9 ? 'checked' : 'trusted' };
      }) : [];
      note(it, 'pass', proof ? 'verify passed, receipt ready' : 'verify passed; no proof was attempted');
      return go(it, 'pr');
    }
    if (s === 'pr') { note(it, 'pr', 'opened a pull request with the receipt'); return go(it, 'ci'); }
    if (s === 'ci') {
      if (!it.fate.ci) { it.fate.ci = true; note(it, 'fail', 'factory-ci failed'); return hold(it, 'failed'); }
      return go(it, 'approve');
    }
    if (s === 'approve') {
      if (!f.approver) return hold(it, 'approve');
      note(it, 'approve', 'approved by the sandbox approver (simulated)'); return go(it, 'merge');
    }
    if (s === 'merge') { note(it, 'merge', 'squash-merged into main'); return go(it, 'deploy'); }
    if (s === 'deploy') { note(it, 'deploy', 'deployed'); return go(it, 'smoke'); }
    if (s === 'smoke') {
      if (it.fate.smoke) { it.state = 'done'; return note(it, 'ship', 'smoke passed. Shipped'); }
      it.state = 'failed'; note(it, 'rollback', 'smoke failed. The last good release is back');
    }
  };

  f.answer = (id, cardId, choice) => {
    const it = byId(id), c = it?.cards.find(x => x.id === cardId);
    if (it?.why !== 'cards' || !c || c.answer !== null || !(choice in c.options)) return;
    c.answer = choice; note(it, 'card', `${c.id} answered by ${who()}`);
    if (it.cards.every(x => x.answer !== null)) work(it);
  };
  f.approve = id => { const it = byId(id); if (it?.why !== 'approve') return; note(it, 'approve', `approved by ${who()}`); go(it, 'merge'); };
  f.sendOn = (id, lane) => {
    const it = byId(id); if (it?.why !== 'human' || !['test', 'proof'].includes(lane)) return;
    it.lane = lane; note(it, 'human', `sent on in the ${lane} lane by ${who()}`); go(it, 'plan');
  };
  f.resume = id => { const it = byId(id); if (it?.why !== 'failed') return; note(it, 'resume', `resumed at ${it.stage} by ${who()}`); it.tries = 0; work(it); };
  // A person certifies or rejects each fact that Auto Ontology proposed. A certified term's name joins its target's names.
  const decide = (key, status) => {
    const x = f.facts.find(y => y.key === key);
    if (x?.status !== 'proposed') return;
    x.status = status;
    if (status === 'certified' && x.kind === 'term') f.cedar.find(c => c.id === x.target)?.names.push(x.value.toLowerCase());
    f.log.push({ t: f.t, item: null, kind: status === 'certified' ? 'certify' : 'reject', text: `${key} ${status} by ${who()}` });
  };
  f.certify = key => decide(key, 'certified');
  f.reject = key => decide(key, 'rejected');
  f.close = id => { const it = byId(id); if (it?.state !== 'wait') return; it.state = 'closed'; it.why = null; note(it, 'close', `closed by ${who()}`); };

  // In autopilot a simulated person clears every wait after a moment.
  const autoClear = it => {
    if (it.why === 'cards') it.cards.forEach(c => f.answer(it.id, c.id, c.rec ?? 0));
    else if (it.why === 'approve') f.approve(it.id);
    else if (it.why === 'human') f.sendOn(it.id, it.route.money.length || it.route.access.length ? 'proof' : 'test');
    else if (it.why === 'failed') f.resume(it.id);
  };

  f.tick = dt => {
    if (f.stopped) return;
    f.t += dt;
    for (const it of f.items) {
      if (it.state === 'wait') { it.wait += dt; if (f.auto && it.wait > 1.5) autoClear(it); continue; }
      if (it.state !== 'work' && it.state !== 'travel') continue;
      it.timer -= dt;
      if (it.timer > 0) continue;
      if (it.state === 'travel') { it.stage = it.next; it.path.push(it.stage); note(it, 'stage', it.stage); work(it); }
      else finish(it);
    }
  };
  return f;
}
