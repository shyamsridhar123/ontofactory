// app.js: draws ontofactory's industrial complex with the film's ink engine (engine/) and wires the page to the factories in sim.js.
import * as T from './engine/toon.js';
import { P, pieEye, mouth, brow, glove, hose, fillLocal } from './engine/parts.js';
import { box3, drawBox, bot, note, signpost, mapChar, ledger, tappy } from './engine/chars.js';
import { clamp, lerp, hash, TAU } from './engine/lib.js';
import { STAGES, TRAVEL, WHY, PRESETS, CEDAR_PRESETS, keywordLane, createFactory, brief as briefOf, label as idLabel } from './sim.js';

const $ = id => document.getElementById(id);
const canvas = $('town'), g = T.init(canvas), S = T.S;
const reduce = matchMedia('(prefers-reduced-motion: reduce)');
const BEAT = 60 / 144; // the film's tempo: a beat is 10 frames at 24 fps, so every beat lands on a drawing of the twos

// ── The complex. X and Z are tiles on the ground, Y is height in world units. iso() matches box3(..., { e: E, turn: 45 }).
// Each factory is a brick hall on its own lot: back walls on Z = 0 and X = 16, the front walls cut away to a sill.
const U = 100, E = .52, CE = Math.cos(E), SE = Math.sin(E), C45 = Math.SQRT1_2, N = 16, L = N * U;
const SLAB = 34, WH = 300, BH = 14, SHAFT = 214, HOSE = 350;
const iso = (X, Z, Y = 0) => [(X + Z) * C45 * U, (Z - X) * C45 * SE * U - Y * CE];
const mix = (a, b, u) => [lerp(a[0], b[0], u), lerp(a[1], b[1], u)];
// The belt runs along the back wall at Z = 0, turns, and runs down the wall at X = 16. Each machine stands behind it.
const TURN = 12, GAP = 24 / 11;
const along = s => s <= TURN ? [1.5 + s, 2.2] : [13.5, 2.2 + s - TURN];
const BELT = Object.fromEntries(STAGES.map((s, i) => [s, along(i * GAP)]));
const ROW1 = Object.fromEntries(STAGES.map((s, i) => [s, i * GAP <= TURN]));
const HOME = Object.fromEntries(STAGES.map(s => { const [x, z] = BELT[s]; return [s, ROW1[s] ? [x, z - 1.3] : [x + 1.3, z]]; }));
const SPOT = { office: [4.95, 4.4], wait: [3.68, 4.4], map: [7, 8.9], ledger: [5.8, 7.7], tappy: [8.3, 10.1], graph: [10.4, 12.9], log: [1.6, 9.4], exit: [13.5, 17.7], bots: [10.23, 3.3], people: [7, 8.9] };
const BOTS = [['plan', 5.86, 3.3, 'PLAN'], ['implement', 10.23, 3.3, 'BUILD'], ['verify', 12.2, 3.35, 'CHECK']];
const LOT = [-1.4, 17.4, -1.4, 19.8], RAIL = 18.6;

// One factory per app. Each has its own adapter, its own Map and its own sim factory.
const WORKS = [
  { key: 'larkspur', app: 'larkspur', name: 'LARKSPUR WORKS', title: 'Larkspur Works', short: 'Larkspur', sub: 'larkspur-erp · Frappe adapter', ox: 0, oz: 0, presets: PRESETS,
    about: 'larkspur-erp is the Frappe app of Larkspur Field Supply Co., a fictitious firm. The Frappe adapter reads its DocType files and hooks and never runs its code, so this Map knows Sales Order, its additional discount percentage and the Sales Manager role.' },
  { key: 'cedar', app: 'cedar', name: 'CEDAR RIDGE MILL', title: 'Cedar Ridge Mill', short: 'Cedar Ridge', sub: 'a legacy database · SQL adapter', ox: 22, oz: 22, presets: CEDAR_PRESETS,
    about: 'Cedar Ridge is a fictitious legacy database. The SQL adapter reads its tables, so this Map knows CUST_MSTR and CREDIT_LMT but not the words people write in issues. NVIDIA Auto Ontology proposes those words. Until a person certifies a term, no brief uses it.' },
];
WORKS.forEach(w => { [w.x, w.y] = iso(w.ox, w.oz); });
const TOWER = iso(19.6, 19.6), COMPLEX = [-320, -1320, 5950, 780], HALL = [-150, -880, 2560, 430], BOUNDS = [-400, -1500, 6050, 950];

const INFO = {
  intake: ['Stage 1', 'Intake', 'The receiving hopper reads the issue. With [intake] allow set, it takes an issue only when an allowed login opened it and added the factory:go label.'],
  route: ['Stage 2', 'Route', 'The signpost is the router. It reads the title, body and labels, never the code, and picks a lane: test for an ordinary change, proof for money or access logic, human when a person must decide first. This complex uses the keyword rule.'],
  plan: ['Stage 3', 'Plan', 'At the drafting table, agents draft the requirements and a build plan from their brief. In the proof lane they add an executable spec, decision cards and frozen checks.'],
  decide: ['Stage 4', 'Decide', 'The test lane skips this stage, so its notes ride the hose over the lever frame. In the proof lane a person answers every card, then the spec is frozen.'],
  implement: ['Stage 5', 'Implement', 'Under the steam hammer, an agent writes the code on the factory/<item-id> branch.'],
  verify: ['Stage 6', 'Verify', 'Runs the tests and static checks, plus the proof checks in the proof lane. Then the seven check rules read both maps and the diff. A failure goes to the fix agent, which gets up to three tries. After that the stage waits for a person.'],
  pr: ['Stage 7', 'Pull request', 'Crates the change as a pull request that carries the receipt.'],
  ci: ['Stage 8', 'CI', 'The signal tower waits for CI on the pushed head: GitHub Actions, or the factory-ci check that the factory\'s own GitHub App posts.'],
  approve: ['Stage 9', 'Approve', 'The booth records the sandbox approver, or waits for a person. The Approver button lets a simulated approver sign.'],
  merge: ['Stage 10', 'Merge', 'Squash-merges the verified head into main.'],
  deploy: ['Stage 11', 'Deploy', 'The crane runs the deploy command.'],
  smoke: ['Stage 12', 'Smoke', 'Runs the smoke test. White smoke means it passed. Black smoke means it failed, and the last good release goes back.'],
  map: ['The ontology', 'The Map', 'A map of the business: its entities, fields, roles, lifecycle events, requirements and contracts. Every agent gets a brief from it, and the seven check rules read it with the code graph and the diff.'],
  graph: ['The other map', 'Code graph', 'The pinboard is the AST code graph of the app. It feeds the impact list that agents get, and the check rules at the end of verify.'],
  office: ['Human lane', 'Foreman\'s office', 'A human-lane item stops after route. A person decides first, then sends it on in the test or proof lane.'],
  log: ['Replayable', 'Factory log', 'The time clock punches a line into factory-runs/attempts.jsonl for every stage attempt, route decision, agent call and human action. Each line holds the sha256 of the line before it, and ontofactory replay recomputes the decision lines.'],
  bots: ['The agents', 'Tin bots', 'Claude Code agents write the plan, the code and the fixes. Each call runs fenced, with only the tools its stage needs.'],
  tower: ['Lights out', 'The water tower', 'In the real factory, ontofactory shift is one pass: Task Scheduler runs it every 30 minutes, and each pass moves at most one item on. This complex runs many items at once, and much faster.'],
  people: ['Business and tech', 'Ledger and Tappy', 'Ledger, a ledger book, stands for the business. Tappy, a typewriter, stands for tech. They read the same map.'],
};
const CEDAR_MAP = ['The ontology', 'The Map', 'This Map comes from the SQL adapter, so it holds table and column names such as CUST_MSTR and CREDIT_LMT. An issue about a customer\'s credit limit matches none of them, and its brief is empty. NVIDIA Auto Ontology proposed business terms for these columns. Certify one, and the next brief finds its column.'];
const GUIDE = {
  file: 'Big discounts need a manager\'s OK. Easy to say. Now try teaching that to software.',
  route: 'The router reads the issue, never the code. Discount and approval are money and access words, so the issue takes the proof lane.',
  plan: 'Before any code exists, the Map hands each agent a brief: Sales Order, its additional discount percentage, and the Sales Manager role.',
  wait_cards: 'The discount policy never says what happens when an approved order changes. So the factory asks you. Answer card D1.',
  freeze: 'Every card has an answer, so the spec is frozen. Only now does an agent write the code.',
  fix: 'Verify failed. The fix agent gets up to three tries.',
  pass: 'The code passes its checks, and the seven check rules read both maps and the diff. The pull request carries a receipt.',
  wait_approve: 'Your turn again: approve the pull request.',
  merge: 'Merge. Deploy. Smoke test.',
  ship: 'White smoke: the smoke test passed. Next door, Cedar Ridge Mill\'s map has only column names. Open its Map to certify what Auto Ontology proposed, or press I to file an issue.',
};

// ── State
let landing = true, guided = false, guideItem = null, guideSaid = new Set(), schedule = [], stopped = false, here = WORKS[0], whole = false;
let clock = 0, epoch = 0, spawnIn = 0;
const fx = [], hits = [];
const cam = { x: 1130, y: -220, z: .6 }, ZOOM = [.16, 2.4];
let vw = innerWidth, vh = innerHeight, dpr = 1, camDirty = true, camTo = null, lastFrame = -1;

function newFactories(opts) {
  const seed = (Math.random() * 1e9) | 0;
  WORKS.forEach((w, i) => Object.assign(w, { f: createFactory({ seed: seed + i * 7919, app: w.app, ...opts }), seen: 0, ended: new Map(), chain: Promise.resolve('0'.repeat(64)), joy: -1, planQ: 0 }));
  epoch++; fx.length = 0; schedule = []; guideSaid = new Set(); stopped = false;
  $('log-lines').replaceChildren(); capQ.length = 0; capUntil = 0; capText = ''; showCap('');
}

// ── Small drawing helpers
let OX = 0, OY = 0, CUR = null; // the hall being drawn: its screen offset, for hit boxes
const path = pts => pts.forEach((p, i) => { const [x, y] = T.tx(p[0], p[1]); i ? g.lineTo(x, y) : g.moveTo(x, y); });
const fill = (pts, col) => { g.setTransform(1, 0, 0, 1, 0, 0); g.beginPath(); path(pts); g.closePath(); g.fillStyle = col; g.fill(); };
const segs = (list, col, w) => { g.setTransform(1, 0, 0, 1, 0, 0); g.beginPath(); for (const s of list) path(s); g.strokeStyle = col; g.lineWidth = Math.max(.6, w * dpr); g.lineCap = 'round'; g.stroke(); };
const measure = (() => { const m = new Map(); return (s, font) => { const k = font + s; if (!m.has(k)) { g.font = font; m.set(k, g.measureText(s).width); } return m.get(k); }; })();
const breath = (t, joy) => reduce.matches ? 0 : (joy ? .15 : .05) * Math.cos(TAU * t / BEAT);
const beat = t => Math.floor(t / BEAT);
const toCss = (wx, wy) => [(wx - cam.x) * cam.z + vw / 2, (wy - cam.y) * cam.z + vh / 2];
const hit = (kind, key, wx, wy, w, h) => { const [x, y] = toCss(wx + OX, wy + OY); hits.push({ kind, key, w: CUR, x0: x - w * cam.z / 2, x1: x + w * cam.z / 2, y0: y - h * cam.z, y1: y + 8 * cam.z }); };
const glance = (t, seed) => { const h1 = hash(Math.floor(t / BEAT / 2) * 7.3 + seed); return [h1 < .33 ? -.6 : h1 < .66 ? .1 : .6, hash(h1 * 9 + seed) < .5 ? -.3 : .2]; };
const lookAt = (from, to) => to ? [clamp((to[0] - from[0]) / 140, -1, 1), clamp((to[1] - from[1]) / 140, -1, 1)] : null;
const OUT = new Set(['done', 'failed', 'closed']);

// Paint on the ground plane, along X or along Z (background: no line boil).
function paint(text, X, Z, alongX, size, col) {
  T.push(); T.translate(...iso(X, Z));
  if (alongX) T.transform(C45, -C45 * SE, C45, C45 * SE, 0, 0); else T.transform(C45, C45 * SE, -C45, C45 * SE, 0, 0);
  T.text(text, 0, 0, { font: `${size}px Limelight`, fill: col }); T.pop();
}
function signBoard(cx, by, label, num, lamp) {
  const font = '17px Limelight', tw = measure(label, font), w = tw + (num ? 50 : 30), sy = by - 26;
  T.stroke([[cx - w * .3, by + 4], [cx - w * .3, sy]], S.lw * .6); T.stroke([[cx + w * .3, by + 4], [cx + w * .3, sy]], S.lw * .6);
  T.shape(T.rr(cx - w / 2, sy - 30, w, 32, 9), { fill: P.white, lw: S.lw * .75 });
  T.text(label, cx + (num ? 10 : 0), sy - 13, { font, fill: P.ink });
  if (num) { T.shape(T.ell(cx - w / 2 + 17, sy - 14, 10, 10, 14), { fill: P.ink, stroke: false }); T.text(String(num), cx - w / 2 + 17, sy - 13, { font: '12px Limelight', fill: P.white }); }
  if (lamp == null) return sy - 30;
  const lx = cx + w / 2 + 4, ly = sy - 42;
  T.stroke([[cx + w / 2 - 10, sy - 28], [lx, ly + 7]], S.lw * .5);
  T.shape(T.ell(lx, ly, 8, 8, 14), { fill: lamp ? P.white : P.dmid, lw: S.lw * .6 });
  if (lamp) for (let k = 0; k < 5; k++) { const a = -Math.PI * (.1 + k * .2); T.stroke([[lx + Math.cos(a) * 13, ly + Math.sin(a) * 13], [lx + Math.cos(a) * 21, ly + Math.sin(a) * 21]], S.lw * .5); }
  return sy - 50;
}
function gear(cx, cy, r, a) {
  const pts = []; for (let i = 0; i < 32; i++) { const b = a + i / 32 * TAU, rr = i % 4 < 2 ? r : r * .76; pts.push([cx + Math.cos(b) * rr, cy + Math.sin(b) * rr]); }
  T.shape(pts, { fill: P.light, lw: S.lw * .55 }); T.shape(T.ell(cx, cy, r * .3, r * .3, 12), { fill: P.ink, stroke: false });
}
function crate(cx, cy, k = 1) {
  T.shape(T.rect(cx - 24 * k, cy - 22 * k, 48 * k, 44 * k), { fill: P.light, lw: S.lw * .6 });
  T.stroke([[cx - 24 * k, cy - 22 * k], [cx + 24 * k, cy + 22 * k]], S.lw * .5); T.stroke([[cx + 24 * k, cy - 22 * k], [cx - 24 * k, cy + 22 * k]], S.lw * .5);
}
function puffs(x, y, t, dark) {
  for (let k = 0; k < 3; k++) { const u = (t * .8 + k / 3) % 1; T.shape(T.ell(x + Math.sin(u * 5 + k * 2) * 9, y - u * 80, 8 + u * 14, 7 + u * 12, 14), { fill: dark ? P.dark : P.white, lw: S.lw * .55 }); }
}
// A machine's body with its shaded right third, and a face like every other character's.
function body(pts, col, sh) {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const [x, y] of pts) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  const xs = x1 - (x1 - x0) * .3;
  T.shape(pts, { fill: col, shade: () => fillLocal([[xs, y0 - 2], [x1 + 4, y0 - 2], [x1 + 4, y1 + 2], [xs, y1 + 2]], sh) });
}
function face(x, y, s, col, o, squeeze = false) {
  const [lx, ly] = o.look || glance(o.t, o.sd), blink = hash(beat(o.t) * 1.7 + o.sd) > .94;
  const eye = { lx, ly, type: squeeze ? 'squeeze' : o.mood === 'fail' ? 'wide' : 'open', lid: blink && !squeeze ? 1 : 0, lidCol: col, lwk: .7 };
  pieEye(x - 14 * s, y, 9 * s, 12 * s, { ...eye, side: 1 }); pieEye(x + 14 * s, y, 9 * s, 12 * s, { ...eye, side: -1 });
  if (o.mood === 'fail') { brow(x - 14 * s, y - 20 * s, 13 * s, 'sad', -1); brow(x + 14 * s, y - 20 * s, 13 * s, 'sad', 1); }
  mouth(x, y + 23 * s, 22 * s, { work: 'grin', wait: 'o', fail: 'wavy' }[o.mood] || 'smile', { open: .5 });
}

// ── The machines, one per stage. Each draws itself around its base and returns where its sign goes: [x, top].
const MACHINE = {
  intake(o) { // a receiving hopper on legs
    for (const s of [-1, 1]) T.stroke([[s * 46, 0], [s * 32, -100]], S.lw * 1.2);
    T.stroke([[-40, -40], [40, -40]], S.lw * .7);
    T.shape(T.rr(-18, -112, 36, 34, 6), { fill: P.dmid });
    if (o.work) T.shape(T.rr(-21 + Math.sin(o.t * 7) * 4, -224, 42, 48, 4), { fill: P.white, lw: S.lw * .55 });
    body([[-72, -194], [72, -194], [34, -104], [-34, -104]], P.pale, P.light);
    T.shape(T.rr(-80, -206, 160, 16, 7), { fill: P.white });
    face(0, -164, .9, P.pale, o);
    return [0, -206];
  },
  plan(o) { // a drafting table, its board tilted at the room
    for (const s of [-1, 1]) T.stroke([[s * 48, 0], [s * 38, -88]], S.lw * 1.2);
    T.stroke([[-42, -42], [42, -42]], S.lw * .7);
    body([[-74, -190], [66, -202], [76, -90], [-76, -86]], P.white, P.pale);
    T.stroke([[-58, -118], [60, -122]], S.lw * .45, { line: P.mid }); T.stroke([[-58, -106], [24, -109]], S.lw * .45, { line: P.mid });
    T.shape([[-72, -98], [74, -103], [74, -94], [-72, -89]], { fill: P.ink, stroke: false });
    face(-4, -160, .85, P.white, o);
    return [0, -202];
  },
  decide(o) { // a lever frame; the middle lever asks the question, and they all rattle while a card waits
    const wob = o.mood === 'wait' && !reduce.matches ? Math.sin(o.t * 10) * 7 : 0;
    for (const [x, s] of [[-40, -1], [40, 1]]) { const tip = [x * 1.2 + s * wob, -144]; T.stroke([[x, -60], tip], S.lw * 1.4); T.shape(T.ell(tip[0], tip[1], 10, 10, 12), { fill: P.dmid }); }
    const q = [-wob * .6, -160]; T.stroke([[0, -60], q], S.lw * 1.6);
    T.shape(T.ell(q[0], q[1], 21, 21, 18), { fill: P.white }); T.text('?', q[0], q[1] + 1, { font: '28px Shrikhand', fill: P.ink });
    body(T.rr(-74, -74, 148, 74, 12), P.pale, P.light);
    face(0, -44, .8, P.pale, o);
    return [0, -184];
  },
  implement(o) { // a steam hammer: the ram has the face and lands on the beat
    const k = o.work && !reduce.matches ? [0, .3, 1, .6, .2][Math.floor(o.t * 12) % 5] : 0, ry = -186 + k * 96;
    for (const s of [-1, 1]) T.shape([[s * 68, 0], [s * 50, -216], [s * 32, -216], [s * 42, 0]], { fill: P.dmid });
    T.shape(T.rr(-27, -294, 54, 60, 9), { fill: P.white });
    if (o.work && k === 0) T.shape(T.ell(40, -300, 13, 10, 12), { fill: P.white, lw: S.lw * .5 });
    T.shape(T.rr(-74, -240, 148, 28, 7), { fill: P.light });
    T.stroke([[0, -214], [0, ry + 2]], S.lw * 1.7);
    T.shape([[-48, 0], [48, 0], [33, -14], [50, -30], [-50, -30], [-33, -14]], { fill: P.ink });
    body(T.rr(-33, ry, 66, 58, 9), P.pale, P.light);
    face(0, ry + 24, .72, P.pale, o, k === 1);
    if (k === 1) for (const s of [-1, 1]) for (const a of [.35, .95]) T.stroke([[s * 52, -34], [s * (52 + 28 * Math.cos(a)), -34 - 28 * Math.sin(a)]], S.lw * .6);
    return [0, -294];
  },
  verify(o) { // an inspection stand: a gauge on top, a magnifier over the belt
    T.stroke([[48, -100], [86, -130]], S.lw * 1.1);
    body(T.rr(-56, -126, 112, 126, 12), P.pale, P.light);
    T.stroke([[0, -126], [0, -142]], S.lw * .9);
    T.shape(T.ell(0, -176, 36, 36, 26), { fill: P.white });
    for (let i = 0; i < 7; i++) { const a = Math.PI * (.8 + i * .2333), c = Math.cos(a), s = Math.sin(a); T.stroke([[c * 26, -176 + s * 26], [c * 32, -176 + s * 32]], S.lw * .45); }
    const na = o.mood === 'fail' ? Math.PI * 2.15 : o.work && !reduce.matches ? Math.PI * (1.5 + .3 * Math.sin(o.t * 6)) : Math.PI * 1.05;
    T.stroke([[0, -176], [Math.cos(na) * 25, -176 + Math.sin(na) * 25]], S.lw * .9);
    T.shape(T.ell(0, -176, 5, 5, 10), { fill: P.ink, stroke: false });
    T.shape(T.ell(100, -142, 23, 23, 20), { fill: 'rgba(252,251,247,.55)', lw: S.lw * 1.1 });
    face(0, -72, .85, P.pale, o);
    return [0, -212];
  },
  pr(o) { // a crating press
    const k = o.work && !reduce.matches ? [0, .4, 1, .7, .3][Math.floor(o.t * 12) % 5] : 0;
    for (const s of [-1, 1]) T.stroke([[s * 60, 0], [s * 60, -208]], S.lw * 1.3);
    T.shape(T.rr(-72, -228, 144, 28, 8), { fill: P.light });
    T.stroke([[0, -200], [0, -150 + k * 24]], S.lw * 1.8);
    T.shape(T.rr(-46, -152 + k * 24, 92, 14, 4), { fill: P.dmid });
    body(T.rect(-48, -114, 96, 114), P.white, P.pale);
    T.stroke([[-40, -106], [40, -106], [40, -8], [-40, -8], [-40, -106]], S.lw * .4, { line: P.light });
    face(0, -66, .85, P.white, o);
    T.text('PR', 28, -22, { font: '15px Limelight', fill: P.mid });
    return [0, -228];
  },
  ci(o) { // a signal box and its three lamps: top while CI runs or fails, bottom when it is clear
    const bl = beat(o.t) % 2, lamps = o.mood === 'fail' ? [1, 0, 0] : o.work ? [bl, 1 - bl, 0] : [0, 0, 1];
    T.shape([[-15, -100], [-7, -250], [7, -250], [15, -100]], { fill: P.dmid });
    T.shape(T.rr(-23, -330, 46, 100, 10), { fill: P.ink });
    lamps.forEach((on, k) => T.shape(T.ell(0, -310 + k * 30, 10, 10, 14), { fill: on ? P.white : P.dark, stroke: false }));
    T.shape([[-66, -94], [0, -134], [66, -94]], { fill: P.dmid });
    body(T.rr(-56, -98, 112, 98, 10), P.white, P.pale);
    face(0, -54, .82, P.white, o);
    return [0, -330];
  },
  approve(o) { // the approver's booth with its hatch
    T.shape([[-62, -152], [0, -196], [62, -152]], { fill: P.dmid });
    body(T.rr(-52, -158, 104, 158, 12), P.pale, P.light);
    T.shape(T.rr(-36, -140, 72, 44, 7), { fill: P.ink });
    if (o.mood === 'wait') T.text('?', 0, -117, { font: '30px Shrikhand', fill: beat(o.t) % 2 ? P.white : P.mid });
    face(0, -62, .85, P.pale, o);
    return [0, -196];
  },
  merge(o) { // a gearbox: two drives become one
    const a = o.work && !reduce.matches ? o.t * 2.4 : 0;
    T.shape(T.rr(-82, -26, 164, 26, 8), { fill: P.dmid });
    T.stroke([[-46, -26], [-46, -72]], S.lw * 1.2); T.stroke([[30, -26], [30, -92]], S.lw * 1.2);
    gear(-46, -84, 36, -a * 52 / 36 + .19); gear(30, -108, 52, a);
    T.shape(T.ell(30, -108, 30, 30, 22), { fill: P.white });
    face(30, -114, .66, P.white, o);
    return [-8, -162];
  },
  deploy(o) { // a loading crane, swinging a crate
    const sway = reduce.matches ? 0 : Math.sin(TAU * o.t / BEAT / 2) * (o.work ? 12 : 4);
    T.shape([[-52, 0], [-42, -250], [-28, -250], [-18, 0]], { fill: P.dmid });
    T.shape([[-54, -262], [98, -250], [98, -236], [-54, -240]], { fill: P.light });
    T.shape(T.rr(-88, -266, 36, 30, 5), { fill: P.ink });
    T.stroke([[80, -236], [80 + sway, -137]], S.lw * .55);
    crate(80 + sway, -124, .6);
    body(T.rr(-78, -106, 84, 106, 10), P.pale, P.light);
    face(-36, -62, .72, P.pale, o);
    return [0, -266];
  },
  smoke(o) { // a test furnace: white smoke on a pass, black on a rollback
    T.shape(T.rect(22, -238, 36, 140), { fill: P.dark });
    T.shape(T.rr(14, -252, 52, 18, 5), { fill: P.ink });
    if (o.act) puffs(40, -262, o.t, o.act === 'bad');
    body(T.rr(-64, -112, 128, 112, 16), P.light, P.mid);
    const glow = o.work || o.act === 'good';
    T.shape(T.rr(-26, -48, 52, 34, 7), { fill: glow ? P.white : P.ink });
    if (glow) for (let k = -1; k <= 1; k++) T.stroke([[k * 13, -42], [k * 13, -20]], S.lw * .5, { line: P.mid });
    face(0, -82, .82, P.light, o);
    return [-34, -112];
  },
};
// Where the line shaft's belt meets each machine, in the machine's own coordinates.
const WHEEL = { intake: [58, -64], plan: [64, -46], decide: [84, -38], implement: [64, -112], verify: [64, -40], pr: [72, -58], ci: [64, -34], approve: [60, -42], merge: [30, -108], deploy: [16, -50] };

function driveBelt(p, q, moving, t) {
  const a = T.tx(p[0], p[1]), c = T.tx(q[0], q[1]), k = dpr * cam.z;
  g.setTransform(1, 0, 0, 1, 0, 0); g.save(); g.lineCap = 'round';
  const two = () => { for (const s of [-1, 1]) { g.beginPath(); g.moveTo(a[0] + s * 9 * k, a[1]); g.lineTo(c[0] + s * 13 * k, c[1]); g.stroke(); } };
  g.strokeStyle = P.ink; g.lineWidth = Math.max(1, 3 * k); two();
  if (moving && !reduce.matches) { g.strokeStyle = P.light; g.lineWidth = Math.max(1, 1.6 * k); g.setLineDash([5 * k, 14 * k]); g.lineDashOffset = -t * 90 * k; two(); }
  g.restore();
  T.shape(T.ell(p[0], p[1], 15, 15, 16), { fill: P.light, lw: S.lw * .6, boil: 0 });
  const r = moving && !reduce.matches ? t * 5 : 0;
  T.stroke([[p[0] - Math.cos(r) * 12, p[1] - Math.sin(r) * 12], [p[0] + Math.cos(r) * 12, p[1] + Math.sin(r) * 12]], S.lw * .5, { boil: 0 });
}
function station(st, i, o) {
  const [x, y] = iso(...HOME[st]), b = breath(o.t, o.joy), wh = WHEEL[st];
  if (o.lamp) T.shape(T.ell(x, y + 6, 112, 52, 26), { fill: 'rgba(252,251,247,.24)', stroke: false, boil: 0 });
  T.shape(T.ell(x, y + 3, 76, 24, 22), { fill: 'rgba(14,13,12,.2)', stroke: false, boil: 0 });
  if (wh) driveBelt(ROW1[st] ? iso(HOME[st][0] + .62, .38, SHAFT) : iso(15.62, HOME[st][1] + .62, SHAFT), [x + wh[0] * (1 - b * .5), y + wh[1] * (1 + b)], o.work, o.t);
  T.push(); T.translate(x, y); T.scale(1 - b * .5, 1 + b);
  const [sx, top] = MACHINE[st](o);
  if (wh && st !== 'merge') {
    T.shape(T.ell(wh[0], wh[1], 17, 17, 16), { fill: P.dmid, lw: S.lw * .6 });
    const r = o.work && !reduce.matches ? o.t * 5 : .6;
    T.stroke([[wh[0] - Math.cos(r) * 13, wh[1] - Math.sin(r) * 13], [wh[0] + Math.cos(r) * 13, wh[1] + Math.sin(r) * 13]], S.lw * .5);
  }
  const sTop = signBoard(sx, top, st === 'pr' ? 'PULL REQUEST' : st.toUpperCase(), i + 1, o.lamp);
  if (st === 'approve' && o.act) {
    T.push(); T.translate(sx + 6, sTop - 30); T.rotate(-.12);
    T.shape(T.rr(-38, -16, 76, 32, 6), { fill: P.white, lw: S.lw * .9 }); T.text('OK', 0, 1, { font: '22px Limelight', fill: P.ink }); T.pop();
  }
  T.pop();
}

// ── The other things on the floor
function officeHut(o) { // the foreman's office, raised on stilts, with stairs
  for (const x of [-54, -20, 20, 54]) T.stroke([[x, 0], [x, -60]], S.lw * 1.1);
  T.stroke([[-60, -32], [60, -32]], S.lw * .6);
  T.stroke([[100, 0], [64, -60]], S.lw * .9);
  for (let k = 1; k < 4; k++) { const y = -k * 15, x = 100 - k * 9; T.stroke([[x - 16, y], [x + 4, y]], S.lw * .6); }
  T.shape([[-80, -186], [0, -226], [80, -186]], { fill: P.dmid });
  body(T.rr(-70, -192, 140, 134, 10), P.pale, P.light);
  T.shape(T.rr(-52, -176, 104, 46, 6), { fill: P.ink }); T.stroke([[0, -176], [0, -130]], S.lw * .5, { line: P.dmid });
  face(0, -98, .8, P.pale, o);
  if (o.waiting) { hose([-66, -116], [-108, -76], 10, 9); glove(-108, -76, Math.PI * .78, 'point', .62); } // beckons the waiting note
  return -226;
}
function timeClock(o) { // the factory log: a time clock that punches a card for every line
  T.shape(T.rr(-14, -102, 28, 102, 5), { fill: P.dmid });
  T.shape(T.rect(16, -96, 30, 64), { fill: P.light, lw: S.lw * .5 });
  for (let k = 0; k < 2; k++) T.shape(T.rect(20, -90 + k * 30, 22, 24), { fill: P.white, lw: S.lw * .4 });
  T.shape(T.rect(-8, -240 - o.punch * 18, 28, 40), { fill: P.white, lw: S.lw * .5 });
  body(T.rr(-48, -222, 96, 124, 12), P.white, P.pale);
  T.shape(T.ell(0, -184, 30, 30, 24), { fill: P.paper });
  for (let i = 0; i < 12; i++) { const a = i / 12 * TAU, c = Math.cos(a), s = Math.sin(a); T.stroke([[c * 24, -184 + s * 24], [c * 28, -184 + s * 28]], S.lw * .35); }
  const ha = (o.minutes % 720) / 720 * TAU - Math.PI / 2, ma = (o.minutes % 60) / 60 * TAU - Math.PI / 2;
  T.stroke([[0, -184], [Math.cos(ha) * 14, -184 + Math.sin(ha) * 14]], S.lw * .9);
  T.stroke([[0, -184], [Math.cos(ma) * 22, -184 + Math.sin(ma) * 22]], S.lw * .6);
  face(0, -134, .62, P.white, o);
  return -222;
}
function pinboard() { // the code graph: cards pinned to a board, strung together
  for (const s of [-1, 1]) T.stroke([[s * 58, 0], [s * 50, -96]], S.lw * 1.1);
  T.shape(T.rr(-86, -212, 172, 124, 9), { fill: P.dmid });
  T.shape(T.rr(-76, -202, 152, 104, 6), { fill: P.light, lw: S.lw * .5 });
  const n = [[-50, -176], [6, -186], [52, -168], [-22, -130], [36, -122]];
  for (const [a, b] of [[0, 3], [1, 3], [1, 4], [2, 4], [3, 4]]) T.stroke([n[a], n[b]], S.lw * .45);
  for (const [x, y] of n) { T.shape(T.rect(x - 16, y - 10, 32, 20), { fill: P.white, lw: S.lw * .45 }); T.shape(T.ell(x, y - 10, 3.5, 3.5, 8), { fill: P.ink, stroke: false }); }
  return -212;
}
function prop([X, Z], o, draw, label, lamp, key) {
  const [x, y] = iso(X, Z), b = breath(o.t, o.joy);
  T.shape(T.ell(x, y + 3, 70, 22, 20), { fill: 'rgba(14,13,12,.18)', stroke: false, boil: 0 });
  T.push(); T.translate(x, y); T.scale(1 - b * .5, 1 + b);
  signBoard(0, draw(o), label, null, lamp);
  T.pop();
  hit(key, key, x, y, 180, 270);
}
const count = (w, kind, status) => w.f.facts.filter(x => x.kind === kind && x.status === status).length;
const chartRows = w => w.key === 'cedar'
  ? [['TABLES', ['CUST_MSTR', 'ORD_HDR', 'PROMO']], ['TERMS', [`${count(w, 'term', 'proposed')} PROPOSED`, `${count(w, 'term', 'certified')} CERTIFIED`]], ['JOINS', [`${count(w, 'join', 'confirmed')} CONFIRMED`, `${count(w, 'join', 'proposed')} PROPOSED`]]]
  : [['RECORDS', ['ORDER', 'INVOICE', 'ITEM']], ['ROLES', ['MANAGER', 'CLERK']], ['RULES', ['OK OVER 10%']]];

// ── The hall: lot, floor, brick walls, line shaft, conveyor, front sill, rail siding
function lot() {
  const [x0, x1, z0, z1] = LOT;
  fill([iso(x0, z0), iso(x0, z1), iso(x0, z1, -SLAB), iso(x0, z0, -SLAB)], '#4A4844');
  fill([iso(x0, z1), iso(x1, z1), iso(x1, z1, -SLAB), iso(x0, z1, -SLAB)], P.dark);
  fill([iso(x0, z0), iso(x1, z0), iso(x1, z1), iso(x0, z1)], '#5B5954');
  T.shape([iso(x0, z0), iso(x1, z0), iso(x1, z1), iso(x1, z1, -SLAB), iso(x0, z1, -SLAB), iso(x0, z0, -SLAB)], { boil: 0, lw: S.lw * .8 });
  T.stroke([iso(x0, z0), iso(x0, z1), iso(x1, z1)], S.lw * .5, { boil: 0 });
}
const PLANKS = Array.from({ length: 31 }, (_, k) => [iso(0, (k + 1) / 2), iso(N, (k + 1) / 2)]);
function floor() {
  fill([iso(0, 0), iso(N, 0), iso(N, N), iso(0, N)], '#B9B6AD');
  if (cam.z > .3) segs(PLANKS, '#A9A69D', 1.2);
}
// A back wall in its own coordinates: x along the wall, 0..L; y up the wall, 0..-WH.
const WALLS = [
  { m: [C45, -C45 * SE, 0, CE, 0, 0], col: P.mid, mortar: '#8A877F', pier: '#A7A49C', saw: true },
  { m: [C45, C45 * SE, 0, CE, N * C45 * U, -N * C45 * SE * U], col: P.dmid, mortar: '#5C5A55', pier: '#78766F', saw: false },
];
const SAW = [[0, -WH]]; for (let x = 0; x < L; x += 200) SAW.push([x + 150, -WH - 54], [x + 150, -WH], [x + 200, -WH]);
const COURSES = [], JOINTS = [];
for (let y = -40, k = 0; y > -WH; y -= 15, k++) { COURSES.push([[0, y], [L, y]]); for (let x = k % 2 ? 17 : 0; x < L; x += 34) JOINTS.push([[x, y], [x, y - 15]]); }
const WINDOWS = Array.from({ length: 8 }, (_, i) => 100 + i * 200);
const MULLIONS = WINDOWS.flatMap(x => [[[x, -66], [x, -200]], [[x - 42, -106], [x + 42, -106]], [[x - 42, -146], [x + 42, -146]], [[x, -158], [x - 30, -188]], [[x, -158], [x + 30, -188]]]);
const STARS = WINDOWS.flatMap((x, i) => [0, 1].map(k => [x - 30 + hash(i * 3.3 + k) * 60, -90 - hash(i * 7.1 + k) * 100]));
function wall(wd, label) {
  T.push(); T.transform(...wd.m);
  T.shape([[0, 0], [L, 0], ...(wd.saw ? [...SAW].reverse() : [[L, -WH], [0, -WH]])], { fill: wd.col, boil: 0, lw: S.lw * .8 });
  if (cam.z > .34) { segs(COURSES, wd.mortar, 1.1); if (cam.z > .55) segs(JOINTS, wd.mortar, 1); }
  T.shape(T.rect(0, -40, L, 40), { fill: P.dark, boil: 0, lw: S.lw * .5 });
  for (let x = 0; x <= L; x += 400) T.shape(T.rect(x - 16, -WH, 32, WH - 40), { fill: wd.pier, boil: 0, lw: S.lw * .45 });
  for (const x of WINDOWS) {
    T.shape(T.rect(x - 52, -66, 104, 12), { fill: P.light, boil: 0, lw: S.lw * .45 });
    T.shape([[x - 42, -66], [x + 42, -66], ...T.arc(x, -158, 42, 42, 0, -Math.PI, 12)], { fill: P.ink, boil: 0, lw: S.lw * .7 });
  }
  for (const [x, y] of STARS) fill(T.ell(x, y, 2.2, 2.2, 6), P.dmid);
  segs(MULLIONS, P.dark, 1.6);
  T.text(label, L / 2, -262, { font: wd.saw ? '46px Limelight' : '30px Limelight', fill: 'rgba(241,238,230,.86)' });
  T.pop();
}
function ends() { // the cut ends of the back walls
  T.shape([iso(0, 0), iso(0, -.3), iso(0, -.3, WH), iso(0, 0, WH)], { fill: P.dark, boil: 0, lw: S.lw * .6 });
  T.shape([iso(N, N), iso(N + .3, N), iso(N + .3, N, WH), iso(N, N, WH)], { fill: P.ink, boil: 0, lw: S.lw * .6 });
}
function shaft() { // the line shaft along both back walls, on brackets
  const a = iso(.3, .38, SHAFT), c = iso(15.62, .38, SHAFT), b = iso(15.62, 15.7, SHAFT), br = [];
  for (let X = 1; X < 15.5; X += 2) br.push([iso(X, .38, SHAFT), iso(X, 0, SHAFT + 30)]);
  for (let Z = 2; Z < 15.7; Z += 2) br.push([iso(15.62, Z, SHAFT), iso(N, Z, SHAFT + 30)]);
  segs(br, P.ink, 2.4 * Math.sqrt(cam.z));
  T.stroke([a, c, b], S.lw * 2.2, { boil: 0 }); T.stroke([a, c, b], S.lw * .9, { boil: 0, line: P.mid });
  T.shape(T.ell(c[0], c[1], 20, 16, 16), { fill: P.dmid, lw: S.lw * .6, boil: 0 });
}
function conveyors(t) {
  const bx = (x0, x1, z, w) => [iso(x0, z - w, BH), iso(x1, z - w, BH), iso(x1, z + w, BH), iso(x0, z + w, BH)];
  const bz = (z0, z1, x, w) => [iso(x - w, z0, BH), iso(x + w, z0, BH), iso(x + w, z1, BH), iso(x - w, z1, BH)];
  const sx = (x0, x1, z) => [iso(x0, z, BH), iso(x1, z, BH), iso(x1, z), iso(x0, z)];
  const sz = (z0, z1, x) => [iso(x, z0, BH), iso(x, z1, BH), iso(x, z1), iso(x, z0)];
  for (const side of [sz(2.2, 4.4, 3.44), sx(1, 13.86, 2.56), sz(1.84, N, 13.14)]) T.shape(side, { fill: P.dark, lw: S.lw * .5, boil: 0 });
  for (const band of [bz(2.2, 4.4, 3.68, .24), bx(1, 13.86, 2.2, .36), bz(1.84, N, 13.5, .36)]) T.shape(band, { fill: P.dmid, lw: S.lw * .6, boil: 0 });
  if (cam.z > .35) {
    const rl = []; for (let X = 1.25; X < 13.2; X += .5) rl.push([iso(X, 1.9, BH), iso(X, 2.5, BH)]); for (let Z = 2.9; Z < N; Z += .5) rl.push([iso(13.2, Z, BH), iso(13.8, Z, BH)]);
    segs(rl, '#5F5D58', 1.4 * Math.sqrt(cam.z));
  }
  // treads move with the notes, on twos
  g.setTransform(1, 0, 0, 1, 0, 0); g.save();
  g.strokeStyle = P.mid; g.lineWidth = 4 * dpr * cam.z; g.lineCap = 'round';
  g.setLineDash([10 * dpr * cam.z, 34 * dpr * cam.z]); g.lineDashOffset = -t * 156 * dpr * cam.z;
  g.beginPath(); path([iso(1, 2.2, BH), iso(13.5, 2.2, BH), iso(13.5, N, BH)]); g.stroke();
  g.beginPath(); path([iso(3.68, 2.4, BH), iso(3.68, 4.4, BH)]); g.stroke();
  g.restore();
}
function curbs() { // what is left of the front walls: a brick sill, open where the belt leaves
  const h = 28, th = .24, top = pts => T.shape(pts, { fill: P.light, boil: 0, lw: S.lw * .5 }), side = (pts, col) => T.shape(pts, { fill: col, boil: 0, lw: S.lw * .6 });
  side([iso(0, 0, h), iso(0, N, h), iso(0, N), iso(0, 0)], P.dmid); top([iso(0, 0, h), iso(th, 0, h), iso(th, N, h), iso(0, N, h)]);
  for (const [x0, x1] of [[0, 12.75], [14.25, N]]) { side([iso(x0, N, h), iso(x1, N, h), iso(x1, N), iso(x0, N)], P.mid); top([iso(x0, N - th, h), iso(x1, N - th, h), iso(x1, N, h), iso(x0, N, h)]); }
}
function rails() {
  const x0 = LOT[0] + .4, x1 = LOT[1] - .3, ties = [];
  for (let X = x0; X <= x1; X += .42) ties.push([iso(X, RAIL - .52), iso(X, RAIL + .52)]);
  segs(ties, P.dark, 6 * cam.z);
  for (const z of [RAIL - .3, RAIL + .3]) { T.stroke([iso(x0, z), iso(x1, z)], S.lw * 1.3, { boil: 0 }); T.stroke([iso(x0, z), iso(x1, z)], S.lw * .5, { boil: 0, line: P.light }); }
  T.shape([iso(x0, RAIL - .62, 46), iso(x0, RAIL + .62, 46), iso(x0, RAIL + .62), iso(x0, RAIL - .62)], { fill: P.light, boil: 0, lw: S.lw * .6 });
}
const WAGON = box3(250, 66, 92, { e: E, turn: 45 }), CRATE = box3(44, 38, 44, { e: E, turn: 45 });
function wagon(shipped) { // shipped changes leave by rail
  const [x, y] = iso(13.5, RAIL, 24);
  T.push(); T.translate(x, y);
  drawBox(WAGON, { front: P.light, left: P.dmid, top: P.dark }, n => { if (n === 'front') T.text('SHIPPED', 0, 2, { font: '24px Limelight', fill: P.ink }); }, { round: 5 });
  for (let k = 0; k < Math.min(4, shipped); k++) {
    const [cx, cy] = iso(-.75 + k * .5, 0, 66); T.push(); T.translate(cx, cy);
    drawBox(CRATE, { front: P.white, left: P.pale, top: P.paper }, () => {}, { round: 4 }); T.pop();
  }
  T.pop();
  for (const dx of [-.8, .8]) { const [wx, wy] = iso(13.5 + dx, RAIL + .47, 20); T.shape(T.ell(wx, wy, 19, 19, 16), { fill: P.dmid, lw: S.lw * .7 }); T.shape(T.ell(wx, wy, 6, 6, 10), { fill: P.ink, stroke: false }); }
  hit('works', 'works', x, y + 20, 200, 120);
}
function chimney(x, y, H, t, smoking) {
  const w0 = 54, w1 = 38, top = y - H;
  T.shape([[x - w0, y], [x - w1, top], [x + w1, top], [x + w0, y]], { fill: P.dmid, boil: 0, shade: () => fillLocal([[x + 10, y], [x + 8, top], [x + w1 + 4, top], [x + w0 + 4, y]], P.dark) });
  for (const k of [.3, .55, .8]) T.stroke([[x - lerp(w0, w1, k), y - H * k], [x + lerp(w0, w1, k), y - H * k]], S.lw * .6, { boil: 0 });
  T.shape(T.rr(x - w1 - 10, top - 24, (w1 + 10) * 2, 28, 5), { fill: P.dark, boil: 0 });
  if (!smoking || reduce.matches) return;
  for (let k = 0; k < 6; k++) { const u = (t * .1 + k / 6) % 1; fill(T.ell(x + u * 280 + Math.sin(u * 7 + k) * 16, top - 40 - u * 170, 28 + u * 64, 22 + u * 44, 18), `rgba(154,151,143,${(.7 * (1 - u)).toFixed(2)})`); }
}
function hoseOverDecide() {
  const pts = []; for (let i = 0; i <= 24; i++) { const u = i / 24, [X, Z] = mix(BELT.plan, BELT.implement, u); pts.push(iso(X, Z, BH + Math.sin(Math.PI * u) * HOSE)); }
  T.stroke(pts, S.lw * 3.4, { boil: 0 }); T.stroke(pts, S.lw * 1.8, { boil: 0, line: P.light });
  for (const p of [pts[0], pts[24]]) T.shape(T.ell(p[0], p[1], 9, 6, 12), { fill: P.ink, stroke: false });
  const [ax, ay] = pts[12];
  T.stroke([[ax, ay], [ax, ay - 22]], S.lw * .5);
  T.shape(T.rr(ax - 46, ay - 48, 92, 26, 7), { fill: P.white, lw: S.lw * .6 });
  T.text('TEST LANE', ax, ay - 34, { font: '14px Limelight', fill: P.ink });
}

// ── The complex around the halls: a plain, a skyline of other mills, a moon, the water tower
const HORIZON = -360, SKY = [];
for (let x = -2800, i = 0; x < 9200; i++) {
  const wd = 150 + hash(i * 3.1) * 190;
  SKY.push({ x, wd, h: 90 + hash(i * 5.7) * 250, roof: Math.floor(hash(i * 7.9) * 3), stack: hash(i * 2.3) > .4 ? 160 + hash(i * 1.3) * 260 : 0, sx: .2 + hash(i * 4.4) * .6, ph: hash(i * 8.8) });
  x += wd + 20 + hash(i * 6.1) * 90;
}
function backdrop(t) {
  T.push(); T.translate(cam.x * .5, cam.y * .3); // farther away, so it moves slower than the complex
  fill([[-1e4, HORIZON], [2e4, HORIZON], [2e4, 1e4], [-1e4, 1e4]], '#302F2C');
  for (const b of SKY) {
    const top = HORIZON - b.h, x1 = b.x + b.wd, pts = [[b.x, HORIZON], [b.x, top]];
    if (b.roof === 1) for (let x = b.x; x + 50 <= x1; x += 50) pts.push([x + 38, top - 20], [x + 38, top], [x + 50, top]);
    else if (b.roof === 2) pts.push([b.x + b.wd / 2, top - 46]);
    pts.push([x1, top], [x1, HORIZON]);
    fill(pts, '#262523');
    if (!b.stack) continue;
    const cx = b.x + b.wd * b.sx, ct = top - b.stack;
    fill([[cx - 13, top + 4], [cx - 9, ct], [cx + 9, ct], [cx + 13, top + 4]], '#262523');
    if (!reduce.matches) for (let k = 0; k < 3; k++) { const u = (t * .05 + b.ph + k / 3) % 1; fill(T.ell(cx + u * 190, ct - 12 - u * 120, 14 + u * 38, 11 + u * 26, 12), `rgba(92,90,85,${(.55 * (1 - u)).toFixed(2)})`); }
  }
  T.pop();
}
function moon() { // fixed to the screen, like a backdrop
  const r = Math.min(vw, vh) * .065, x = vw * (landing ? .82 : .62), y = Math.max(r + (vw < 900 ? 170 : 100), vh * .18);
  T.setM([dpr, 0, 0, dpr, 0, 0]);
  T.shape(T.ell(x, y, r, r, 36), { fill: P.paper, lw: S.lw * .8, boil: 0 });
  T.shape(T.ell(x + r * .34, y - r * .36, r * .17, r * .14, 14), { fill: P.pale, stroke: false, boil: 0 });
  T.shape(T.ell(x - r * .42, y + r * .42, r * .12, r * .1, 12), { fill: P.pale, stroke: false, boil: 0 });
  pieEye(x - r * .3, y - r * .06, r * .11, r * .14, { type: 'happy', side: 1, lwk: .6 }); pieEye(x + r * .22, y - r * .06, r * .11, r * .14, { type: 'happy', side: -1, lwk: .6 });
  mouth(x - r * .04, y + r * .32, r * .32, 'smile', { open: .3 });
}
// The water tower: a landmark with the complex's name, like the factory sign at the start of the film.
function tower([x, y], t, joy) {
  const pad = [iso(18.5, 18.5), iso(20.7, 18.5), iso(20.7, 20.7), iso(18.5, 20.7)], dn = p => [p[0], p[1] + SLAB * CE];
  fill([pad[0], pad[3], dn(pad[3]), dn(pad[0])], '#4A4844'); fill([pad[3], pad[2], dn(pad[2]), dn(pad[3])], P.dark); fill(pad, '#5B5954');
  T.shape([pad[0], pad[1], pad[2], dn(pad[2]), dn(pad[3]), dn(pad[0])], { boil: 0, lw: S.lw * .7 });
  const b = breath(t, joy), r = 62, ry = r * SE, H = 150, top = -H - 84;
  T.push(); T.translate(x, y); T.scale(1 - b * .5, 1 + b);
  for (const a of [.25, .75, 1.25, 1.75].map(k => k * Math.PI)) T.stroke([[Math.cos(a) * r * .7, -H + Math.sin(a) * ry * .7], [Math.cos(a) * r * 1.05, Math.sin(a) * ry * 1.05]], S.lw * 1.2);
  T.stroke(T.arc(0, -H * .45, r * .9, ry * .9, 0, Math.PI, 14), S.lw * .6);
  T.shape([[r, top], ...T.arc(0, -H, r, ry, 0, Math.PI, 16), [-r, top], ...T.arc(0, top, r, ry, Math.PI, TAU, 16)],
    { fill: P.white, shade: () => fillLocal([[r * .45, top - ry], [r * 1.1, top - ry], [r * 1.1, -H + ry], [r * .45, -H + ry]], P.light) });
  T.shape(T.ell(0, top, r, ry, 32), { fill: P.pale, lw: S.lw * .8 });
  T.shape([[-r * 1.04, top], [0, top - 48], [r * 1.04, top], ...T.arc(0, top, r * 1.04, ry * 1.04, 0, Math.PI, 14)], { fill: P.dmid, lw: S.lw * .8 });
  T.shape(T.ell(0, top - 52, 7, 7, 12), { fill: P.white, lw: S.lw * .6 });
  const blink = hash(beat(t) * 2.9) > .95, [lx, ly] = glance(t, 4.4);
  for (const s of [-1, 1]) pieEye(s * 15, top + ry + 14, 8.5, 11.5, { lx, ly, lid: blink ? 1 : 0, lidCol: P.white, lwk: .7, side: -s });
  mouth(0, top + ry + 33, 20, joy ? 'beam' : 'smile', { open: .5 });
  T.text('ontofactory', -4, top + ry + 58, { font: '17px Shrikhand', fill: P.ink });
  T.pop();
  hit('tower', 'tower', x, y, r * 2.2, H + 150);
}

// ── Where a note is. Notes at the same station stand side by side. Y is height above the belt.
function place(w, it, crowd) {
  if (OUT.has(it.state)) {
    if (!w.ended.has(it.id)) w.ended.set(it.id, clock);
    const age = clock - w.ended.get(it.id);
    if (age > 2.6) return null;
    if (it.state === 'done') { const u = clamp(age / 2.2), at = mix(BELT.smoke, SPOT.exit, u); return { at, u, walk: true, Y: clamp((at[1] - 16) / 1.7) * 64, alpha: 1 - clamp((age - 1.8) / .8) }; }
    return { at: BELT[it.stage], alpha: 1 - clamp((age - 1.3) / 1.3) };
  }
  if (it.state === 'travel') {
    const u = clamp(1 - it.timer / TRAVEL);
    if (it.from === 'plan' && it.next === 'implement') return { at: mix(BELT.plan, BELT.implement, u), Y: Math.sin(Math.PI * u) * HOSE, u, fly: true };
    if (it.from === 'route' && it.route.lane === 'human') return { at: u < .5 ? mix(SPOT.wait, BELT.route, u * 2) : mix(BELT.route, BELT.plan, u * 2 - 1), u, walk: true };
    return { at: along(lerp(STAGES.indexOf(it.from) * GAP, STAGES.indexOf(it.next) * GAP, u)), u, walk: true };
  }
  if (it.why === 'human') { const u = clamp(it.wait / 1.2); return { at: mix(BELT.route, SPOT.wait, u), u, walk: u < 1 }; }
  const here = crowd.get(it.stage), k = here.indexOf(it) - (here.length - 1) / 2, [X, Z] = BELT[it.stage];
  return { at: ROW1[it.stage] ? [X + k * .45, Z] : [X, Z + k * .45] };
}
function drawNote(it, p, t) {
  const [x, y] = iso(p.at[0], p.at[1], (p.Y || 0) + BH), walking = p.walk && !reduce.matches, u = p.u || 0;
  const sw = walking ? Math.sin(TAU * u * 3) : 0, hop = walking ? Math.abs(Math.sin(Math.PI * u * 3)) * 14 : 0;
  const waiting = it.state === 'wait', fail = it.why === 'failed' || it.state === 'failed', row1 = ROW1[it.next || it.stage];
  const look = it.state === 'travel' ? [row1 ? .6 : .3, row1 ? -.3 : .4] : glance(t, it.n * 5.7);
  const eyes = it.state === 'done' ? { type: 'happy' } : it.state === 'failed' ? { type: 'shut' } : { lx: look[0], ly: look[1], type: waiting ? 'wide' : 'open' };
  const mood = it.state === 'done' ? 'beam' : it.state === 'failed' ? 'frown' : fail ? 'wavy' : waiting ? 'o' : it.state === 'travel' ? 'grin' : 'smile';
  g.globalAlpha = p.alpha ?? 1;
  note({ x, y: y - hop, k: .5, t, tag: 'GO', tagSwing: Math.sin(t * 7 + it.n), eyes, mouth: { type: mood, open: .45 },
    armL: { x: -48, y: -38 + sw * 6, hand: 'open', bend: 8 },
    armR: waiting ? { x: 46, y: -118 + Math.sin(t * 9) * 4, hand: 'wave', bend: -10 } : { x: 48, y: -38 - sw * 6, hand: 'open', bend: -8 },
    legL: { x: -18 + 9 * sw, y: -7 * Math.max(0, sw) }, legR: { x: 18 - 9 * sw, y: -7 * Math.max(0, -sw) },
    lines: (x0, y0, w, h) => T.text(it.id, -2, y0 + h * .88, { font: '15px Limelight', fill: P.ink }) });
  g.globalAlpha = 1;
  if (waiting) {
    const by = y - hop - 68;
    T.shape(T.ell(x + 20, by, 15, 15, 16), { fill: P.white, lw: S.lw * .7 });
    T.shape([[x + 9, by + 11], [x + 4, by + 22], [x + 16, by + 13]], { fill: P.white, lw: S.lw * .6 });
    T.text('!', x + 20, by + 1, { font: '22px Shrikhand', fill: P.ink });
  }
  if (!OUT.has(it.state)) hit('item', it.id, x, y, 62, 96);
}
// A brief from the Map to the station whose agent is working: every agent gets a brief from the ontology.
function briefLine(b) {
  const [mx, my] = iso(...SPOT.map), [sx, sy] = iso(...HOME[b.st]), a = [mx, my - 150], c = [sx, sy - 120];
  const ctrl = [(a[0] + c[0]) / 2, Math.min(a[1], c[1]) - 120], m = [.25 * a[0] + .5 * ctrl[0] + .25 * c[0], .25 * a[1] + .5 * ctrl[1] + .25 * c[1]];
  const A = T.tx(...a), C = T.tx(...c), K = T.tx(...ctrl), alpha = 1 - clamp((clock - b.t0) / 1.6);
  g.setTransform(1, 0, 0, 1, 0, 0); g.save(); g.globalAlpha = alpha;
  g.strokeStyle = P.ink; g.lineWidth = 2.2 * dpr; g.setLineDash([3 * dpr, 7 * dpr]); g.lineCap = 'round';
  g.beginPath(); g.moveTo(A[0], A[1]); g.quadraticCurveTo(K[0], K[1], C[0], C[1]); g.stroke(); g.restore();
  g.globalAlpha = alpha;
  const w = measure(b.text, '13px Limelight') + 22;
  T.shape(T.rr(m[0] - w / 2, m[1] - 15, w, 28, 8), { fill: b.empty ? P.dmid : P.white, lw: S.lw * .6 });
  T.text(b.text, m[0], m[1] - 1, { font: '13px Limelight', fill: b.empty ? P.white : P.ink });
  g.globalAlpha = 1;
}

function hall(w, t) {
  CUR = w; OX = w.x; OY = w.y;
  T.push(); T.translate(w.x, w.y);
  const f = w.f, joy = clock < w.joy, list = [], yard = [], depth = ([X, Z]) => iso(X, Z)[1];
  chimney(...iso(17.7, -1.7), 880, t, !stopped && f.items.some(i => !OUT.has(i.state)));
  lot(); floor(); WALLS.forEach(wd => wall(wd, wd.saw ? w.name : w.sub)); ends(); rails(); shaft(); conveyors(t);
  hit('works', 'works', ...iso(8, 0, 262).map((v, k) => k ? v + 40 : v), 560, 80);
  paint('PROOF LANE', 6.95, 2.95, true, 21, 'rgba(252,251,247,.55)');
  paint('HUMAN LANE', 3.05, 3.4, false, 15, 'rgba(252,251,247,.55)');

  const live = f.items.filter(i => !OUT.has(i.state) || !w.ended.has(i.id) || clock - w.ended.get(i.id) < 2.6);
  const crowd = new Map(STAGES.map(s => [s, []]));
  for (const it of live) if ((it.state === 'work' || it.state === 'wait') && it.why !== 'human') crowd.get(it.stage).push(it);
  const places = new Map(live.map(it => [it, place(w, it, crowd)]));
  const posOf = it => { const p = places.get(it); return p && iso(p.at[0], p.at[1], (p.Y || 0) + BH); };
  const recent = (k, s = 1.3) => fx.filter(e => e.w === w && e.k === k && clock - e.t0 < s).pop();

  STAGES.forEach((st, i) => {
    const here = crowd.get(st), coming = live.find(it => it.state === 'travel' && it.next === st);
    const mood = here.some(it => it.why === 'failed') ? 'fail' : here.some(it => it.state === 'wait') ? 'wait' : here.length ? 'work' : 'idle';
    const lamp = mood === 'work' ? 1 : mood === 'idle' ? 0 : beat(t) % 2;
    const target = here[0] || coming, hx = iso(...HOME[st]), look = lookAt([hx[0], hx[1] - 100], target && posOf(target));
    if (st === 'route') {
      const r = recent('route'), reading = here.length > 0;
      list.push({ d: depth(HOME.route), f: () => {
        if (lamp) T.shape(T.ell(hx[0], hx[1] + 6, 100, 48, 26), { fill: 'rgba(252,251,247,.24)', stroke: false, boil: 0 });
        const ext = r ? ['test', 'proof', 'human'].map(l => l === r.lane ? 1.15 : .45) : [.85, .85, .85], lk = look || glance(t, 2.2);
        signpost({ x: hx[0], y: hx[1], k: .3, t, ext, glasses: reading ? 1 : 0, eyes: { lx: lk[0], ly: lk[1], lid: hash(beat(t) * 2.3) > .94 ? 1 : 0, lidCol: P.pale }, mouth: { type: reading ? 'o' : r ? 'grin' : 'smile' } });
        T.push(); T.translate(hx[0], hx[1] - 112); signBoard(0, 0, 'ROUTE', 2, lamp); T.pop();
        hit('station', st, hx[0], hx[1], 140, 220);
      } });
      return;
    }
    const act = st === 'approve' ? recent('approve') : st === 'smoke' ? (recent('rollback', 2.4) ? 'bad' : here.length || recent('ship', 1.6) ? 'good' : null) : null;
    list.push({ d: depth(HOME[st]), f: () => {
      station(st, i, { t, mood, lamp, work: mood === 'work', act, joy, look, sd: i * 3.1 + 1 });
      hit('station', st, hx[0], hx[1], 170, 260);
    } });
  });

  const waitHere = live.some(it => it.why === 'human'), punched = !!recent('log', .4), minutes = (22 * 60 + Math.floor(f.t)) % 1440;
  list.push({ d: depth(SPOT.office), f: () => prop(SPOT.office, { t, joy, sd: 9.1, mood: waitHere ? 'wait' : 'idle', waiting: waitHere }, officeHut, 'FOREMAN\'S OFFICE', waitHere ? beat(t) % 2 : 0, 'office') });
  list.push({ d: depth(SPOT.log), f: () => prop(SPOT.log, { t, joy, sd: 5.3, mood: 'idle', minutes, punch: punched ? 1 : 0 }, timeClock, 'FACTORY LOG', punched ? 1 : 0, 'log') });
  list.push({ d: depth(SPOT.graph), f: () => prop(SPOT.graph, { t, joy }, pinboard, 'CODE GRAPH', null, 'graph') });

  const brief = recent('brief', 1.6);
  list.push({ d: depth(SPOT.map), f: () => {
    const [x, y] = iso(...SPOT.map), tgt = brief && iso(...HOME[brief.st]), lk = lookAt([x, y - 150], tgt) || glance(t, 9.9);
    mapChar({ x, y, k: .42, open: 2, t, eyes: { lx: lk[0], ly: lk[1], lid: hash(beat(t) * 3.7) > .95 ? 1 : 0, lidCol: P.paper }, mouth: { type: brief ? 'grin' : 'smile' }, sy: 1 + breath(t, joy) * .6,
      chart: (W, H, x0, y0) => {
        chartRows(w).forEach(([head, boxes], c) => {
          const cx = x0 + W * (c + .5) / 3;
          T.text(head, cx, y0 + 124, { font: '19px "IM Fell English SC"', fill: P.ink });
          boxes.forEach((b, r) => { const by = y0 + 150 + r * 44; T.shape(T.rr(cx - 62, by, 124, 32, 7), { fill: P.white, lw: S.lw * .55 }); T.text(b, cx, by + 17, { font: '14px "IM Fell English SC"', fill: P.ink }); });
        });
        T.stroke([[x0 + W / 6 + 62, y0 + 166], [x0 + W / 2 - 62, y0 + 166]], S.lw * .4, { line: P.dmid });
        T.stroke([[x0 + W / 2 + 62, y0 + 166], [x0 + W * 5 / 6 - 62, y0 + 166]], S.lw * .4, { line: P.dmid });
      } });
    hit('map', 'map', x, y, 190, 180);
  } });
  list.push({ d: depth(SPOT.ledger), f: () => {
    const [x, y] = iso(...SPOT.ledger), b = breath(t, joy);
    ledger({ x, y, k: .3, t, sy: 1 + b, sx: 1 - b * .5, tail: 'wag', eyes: { lx: .5, ly: -.2, type: joy ? 'happy' : 'open', lid: hash(beat(t) * 4.1) > .95 ? 1 : 0 }, mouth: { type: joy ? 'beam' : 'smile' },
      armL: { x: -100, y: -72, hand: 'open', bend: -10 }, armR: joy ? { x: 118, y: -240, hand: 'wave', bend: 10 } : { x: 100, y: -72, hand: 'open', bend: 10 } });
    hit('people', 'people', x, y, 80, 100);
  } });
  list.push({ d: depth(SPOT.tappy), f: () => {
    const [x, y] = iso(...SPOT.tappy), b = breath(t, joy);
    tappy({ x, y, k: .28, t, sy: 1 + b, sx: 1 - b * .5, turn: -14, sheet: { h: 46, lines: .6 }, bell: joy ? 1 : 0, eyes: { lx: -.5, ly: -.2, type: joy ? 'happy' : 'open', lid: hash(beat(t) * 5.3) > .95 ? 1 : 0, lidCol: P.light }, mouth: { type: joy ? 'beam' : 'smile' },
      armL: joy ? { x: -170, y: -250, hand: 'wave', bend: -10 } : { x: -150, y: -52, hand: 'open', bend: -10 }, armR: { x: 150, y: -52, hand: 'open', bend: 10 } });
    hit('people', 'people', x, y, 80, 100);
  } });

  w.planQ = lerp(w.planQ, f.items.some(i => i.why === 'cards') ? 1 : 0, .3);
  const fixing = live.find(i => i.stage === 'verify' && i.state === 'work' && i.tries > 0);
  for (const [st, X, Z, label] of [...BOTS, ...(fixing ? [['verify', 11.35, 3.95, 'FIX']] : [])]) {
    const working = crowd.get(st).some(i => i.state === 'work'), here = crowd.get(st)[0];
    list.push({ d: depth([X, Z]), f: () => {
      const [x, y] = iso(X, Z), s = Math.sign(Math.cos(TAU * t / BEAT * 2)) || 1, b = breath(t, joy);
      const lk = lookAt([x, y - 70], here && posOf(here)) || glance(t, X * 3);
      bot({ x, y, k: .5, t, label, turn: 18, sy: 1 + b, sx: 1 - b * .5, key: t * (working ? 12 : 2), q: label === 'PLAN' ? w.planQ : 0,
        eyes: { lx: lk[0], ly: lk[1], lid: hash(beat(t) * 1.3 + X) > .95 ? 1 : 0, lidCol: P.pale }, mouth: { type: working ? 'grin' : w.planQ > .5 && label === 'PLAN' ? 'o' : 'smile' },
        armL: working ? { x: -26, y: -66 + s * 7, hand: 'fist', front: true, bend: 14 } : { x: -58, y: -36, hand: 'open', bend: 10 },
        armR: working ? { x: 26, y: -66 - s * 7, hand: 'fist', front: true, bend: -14 } : { x: 58, y: -36, hand: 'open', bend: -10 } });
      hit('bots', 'bots', x, y, 90, 120);
    } });
  }

  list.push({ d: depth(BELT.decide) - 1, f: hoseOverDecide });
  for (const [it, p] of places) if (p) (p.at[1] > N ? yard : list).push({ d: depth(p.at) + .5, f: () => drawNote(it, p, t) });
  yard.push({ d: depth([13.5, RAIL]), f: () => wagon(f.items.filter(i => i.state === 'done').length) });
  list.sort((a, b) => a.d - b.d).forEach(o => o.f());
  curbs();
  yard.sort((a, b) => a.d - b.d).forEach(o => o.f());
  if (brief) briefLine(brief);
  T.pop();
}

// ── One drawing. Called on twos (12 a second), and on every frame while the camera moves.
const inView = (x0, y0, x1, y1) => { const hw = vw / 2 / cam.z, hh = vh / 2 / cam.z; return x1 > cam.x - hw && x0 < cam.x + hw && y1 > cam.y - hh && y0 < cam.y + hh; };
function draw(t) {
  hits.length = 0;
  T.frame(t, { amp: reduce.matches ? 0 : .8 * dpr * clamp(cam.z, .6, 1.3) });
  S.lw = 3.1 * Math.pow(clamp(cam.z, .3, 1.6), .7); S.lwScale = dpr;
  g.setTransform(1, 0, 0, 1, 0, 0); g.fillStyle = P.dark; g.fillRect(0, 0, canvas.width, canvas.height);
  moon();
  T.setM([cam.z * dpr, 0, 0, cam.z * dpr, (vw / 2 - cam.x * cam.z) * dpr, (vh / 2 - cam.y * cam.z) * dpr]);
  backdrop(t);
  for (const w of WORKS) if (inView(w.x - 250, w.y - 1750, w.x + 2750, w.y + 820)) hall(w, t);
  CUR = null; OX = OY = 0;
  if (inView(TOWER[0] - 220, TOWER[1] - 430, TOWER[0] + 220, TOWER[1] + 120)) tower(TOWER, t, WORKS.some(w => clock < w.joy));
  if (!reduce.matches) dust(t);
}
// Film damage: dust specks and the odd scratch, in screen space, changing on twos.
function dust(t) {
  const fr = Math.floor(t * 12), W = canvas.width, H = canvas.height;
  g.setTransform(1, 0, 0, 1, 0, 0);
  for (let i = 0; i < 5; i++) {
    const a = hash(fr * 7.13 + i * 1.7), b = hash(fr * 3.31 + i * 9.7);
    g.fillStyle = a > .5 ? 'rgba(14,13,12,.5)' : 'rgba(252,251,247,.45)';
    g.beginPath(); g.ellipse(a * W, b * H, (1.2 + b * 2.4) * dpr, (.8 + a * 1.8) * dpr, a * 3, 0, TAU); g.fill();
  }
  const s = Math.floor(t * 1.5);
  if (hash(s * 1.1) > .55) {
    const x = (hash(s * 2.7) * .8 + .1) * W + Math.sin(t * 3) * 18 * dpr;
    g.strokeStyle = 'rgba(252,251,247,.2)'; g.lineWidth = 1.2 * dpr; g.beginPath(); g.moveTo(x, 0); g.lineTo(x + 5 * dpr, H); g.stroke();
  }
}

// ── Camera
function resize() {
  vw = innerWidth; vh = innerHeight; dpr = Math.min(1.5, devicePixelRatio || 1);
  canvas.width = Math.round(vw * dpr); canvas.height = Math.round(vh * dpr); camDirty = true;
}
const viewOf = () => whole ? COMPLEX : [here.x + HALL[0], here.y + HALL[1], here.x + HALL[2], here.y + HALL[3]];
function fitZoom(v) { return clamp(Math.min(vw / (v[2] - v[0] + 80), (vh - 170) / (v[3] - v[1] + 60)), ZOOM[0], 1.4); }
// The title pans slowly along the complex, to the right of the hero text.
function landingCam(c) {
  const z = clamp(fitZoom(COMPLEX) * 1.7, ZOOM[0], 1), half = vw / z / 2, lo = COMPLEX[0] + half - (vw > 720 ? vw * .22 / z : 0), hi = COMPLEX[2] - half;
  cam.z = z; cam.x = hi > lo ? lerp(lo, hi, .5 - .5 * Math.cos(c * .05)) : (COMPLEX[0] + COMPLEX[2]) / 2; cam.y = -260; camDirty = true;
}
function fit() {
  if (landing) return landingCam(reduce.matches ? 0 : clock);
  const v = viewOf(); cam.z = fitZoom(v); cam.x = (v[0] + v[2]) / 2; cam.y = (v[1] + v[3]) / 2 + 10 / cam.z;
  camTo = null; camDirty = true;
}
function keepIn() { cam.x = clamp(cam.x, BOUNDS[0], BOUNDS[2]); cam.y = clamp(cam.y, BOUNDS[1], BOUNDS[3]); cam.z = clamp(cam.z, ZOOM[0], ZOOM[1]); camDirty = true; }
function zoomAt(px, py, k) {
  const z = clamp(cam.z * k, ZOOM[0], ZOOM[1]), wx = (px - vw / 2) / cam.z + cam.x, wy = (py - vh / 2) / cam.z + cam.y;
  cam.z = z; cam.x = wx - (px - vw / 2) / z; cam.y = wy - (py - vh / 2) / z; camTo = null; keepIn();
}
function focusOn(w, [X, Z]) { here = w; whole = false; const [x, y] = iso(X, Z); camTo = { x: x + w.x, y: y + w.y - 60, z: Math.max(cam.z, .9) }; }

// ── Pointer and keys
const ptrs = new Map(); let drag = null, pinch = null;
const spread = () => { const [a, b] = [...ptrs.values()]; return Math.hypot(a[0] - b[0], a[1] - b[1]) || 1; };
canvas.addEventListener('pointerdown', e => {
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  canvas.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, [e.clientX, e.clientY]);
  if (ptrs.size === 1) drag = { x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY, moved: false };
  else if (ptrs.size === 2) { pinch = { d: spread(), z: cam.z }; drag = null; }
});
canvas.addEventListener('pointermove', e => {
  if (ptrs.has(e.pointerId)) ptrs.set(e.pointerId, [e.clientX, e.clientY]);
  if (pinch && ptrs.size === 2) { const [a, b] = [...ptrs.values()]; zoomAt((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, pinch.z * spread() / pinch.d / cam.z); return; }
  if (drag && ptrs.has(e.pointerId)) {
    if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) > 5) { drag.moved = true; canvas.classList.add('dragging'); }
    if (drag.moved) { cam.x -= (e.clientX - drag.lx) / cam.z; cam.y -= (e.clientY - drag.ly) / cam.z; camTo = null; keepIn(); }
    drag.lx = e.clientX; drag.ly = e.clientY; return;
  }
  canvas.classList.toggle('pointing', !!pick(e.clientX, e.clientY));
});
const release = e => {
  if (!ptrs.has(e.pointerId)) return;
  ptrs.delete(e.pointerId);
  if (drag && !drag.moved && e.type === 'pointerup') click(e.clientX, e.clientY);
  if (ptrs.size === 1) { const [p] = ptrs.values(); drag = { x: p[0], y: p[1], lx: p[0], ly: p[1], moved: true }; pinch = null; } // the finger left after a pinch pans
  if (!ptrs.size) { drag = null; pinch = null; canvas.classList.remove('dragging'); }
};
for (const k of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(k, release);
canvas.addEventListener('wheel', e => { e.preventDefault(); if (!landing) zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * .0015)); }, { passive: false });
function pick(x, y) {
  const inside = h => x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1;
  for (let i = hits.length - 1; i >= 0; i--) if (hits[i].kind === 'item' && inside(hits[i])) return hits[i];
  for (let i = hits.length - 1; i >= 0; i--) if (inside(hits[i])) return hits[i];
  return null;
}
function click(x, y) {
  if (landing) return;
  const hh = pick(x, y); if (!hh) return;
  if (hh.w) here = hh.w;
  if (hh.kind === 'item') { const it = hh.w.f.items.find(i => i.id === hh.key); if (it) openItem(hh.w, it); }
  else openInfo(hh.w, hh.key);
}
addEventListener('keydown', e => {
  if (landing || e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.('input, textarea, select') || document.querySelector('dialog[open]')) return;
  const k = e.key.toLowerCase(), pan = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] }[k];
  if (pan) { cam.x += pan[0] * 80 / cam.z; cam.y += pan[1] * 80 / cam.z; camTo = null; keepIn(); }
  else if (k === 'i') openFile(); else if (k === 's') toggleStop(); else if (k === 'a') toggleApprover(); else if (k === 'f') toggleFull(); else if (k === 'w') nextWait();
  else if (k === '+' || k === '=') zoomAt(vw / 2, vh / 2, 1.2); else if (k === '-' || k === '_') zoomAt(vw / 2, vh / 2, 1 / 1.2); else if (k === '0') toggleWhole();
  else if (k === 'escape') ['info', 'legend', 'log'].forEach(closePanel);
  else return;
  e.preventDefault();
});
addEventListener('resize', () => { resize(); if (landing) fit(); });

// ── Page bits
function h(tag, props = {}, ...kids) { const el = Object.assign(document.createElement(tag), props); el.append(...kids.flat().filter(k => k != null && k !== false)); return el; }
function btn(label, onClick, cls = '') { const b = h('button', { className: `btn ${cls}`, type: 'button' }, label); b.addEventListener('click', onClick); return b; }
// Captions run on the factory clock. A queued wait caption is dropped once its item has moved on, and STOP keeps the one on screen.
const capQ = []; let capUntil = 0, capText = '', capShown = null;
function say(text, hold, then, it) { if (capQ.length > 4) capQ.shift(); capQ.push([text, hold ?? clamp(text.split(' ').length * .3, 2.4, 6), then, it]); }
function showCap(text) {
  if (text === capShown) return; capShown = text;
  $('caption-text').textContent = text; $('caption').hidden = !text; $('sr-cap').textContent = text;
}
function captions(now) {
  if (stopped) return showCap('STOP. The line is halted. Press S to start it again.');
  if (now < capUntil) return showCap(capText);
  let next; while ((next = capQ.shift()) && next[3] && next[3].state !== 'wait');
  if (next) { capText = next[0]; capUntil = now + next[1]; showCap(capText); next[2]?.(); } else { capText = ''; showCap(''); }
}
const proposed = () => guided || landing ? 0 : WORKS[1].f.facts.filter(x => x.status === 'proposed').length;
function counts() {
  let wait = proposed(), line = 0, ship = 0, back = 0, usd = 0;
  for (const w of WORKS) { usd += w.f.spend; for (const it of w.f.items) { if (it.state === 'wait') wait++; else if (it.state === 'work' || it.state === 'travel') line++; else if (it.state === 'done') ship++; else if (it.state === 'failed') back++; } }
  $('c-wait').querySelector('b').textContent = wait; $('c-wait').classList.toggle('hot', wait > 0);
  $('c-line').querySelector('b').textContent = line; $('c-ship').querySelector('b').textContent = ship; $('c-back').querySelector('b').textContent = back;
  $('c-usd').querySelector('b').textContent = usd.toFixed(2);
}
let clockMin = -1;
function clockFace() {
  const m = Math.floor(WORKS[0].f.t); if (m === clockMin) return; clockMin = m;
  const mins = m % 480, hh = (22 + Math.floor(mins / 60)) % 24, mm = mins % 60;
  $('clock').firstElementChild.textContent = `Night ${1 + Math.floor(m / 480)} · ${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}
async function sha256(s) {
  if (!crypto.subtle) return '-'.repeat(64);
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)))].map(b => b.toString(16).padStart(2, '0')).join('');
}
// Each factory keeps its own chained log, as each repository keeps its own attempts.jsonl.
function logLine(w, l) {
  const mine = epoch, text = JSON.stringify({ t: +l.t.toFixed(2), item: l.item, kind: l.kind, text: l.text });
  w.chain = w.chain.then(async prev => {
    if (mine !== epoch) return prev;
    const ul = $('log-lines'); ul.prepend(h('li', {}, h('code', {}, prev.slice(0, 8)), h('span', {}, h('b', {}, `${w.short}: `), l.text)));
    while (ul.children.length > 80) ul.lastChild.remove();
    return sha256(prev + '\n' + text);
  });
}
const briefTag = b => b.length ? `${idLabel(b[0]).split('.').pop().replace(/_/g, ' ').toUpperCase()}${b.length > 1 ? ` +${b.length - 1}` : ''}` : 'NOTHING MATCHES';
function onEvent(w, l) {
  const it = l.item && w.f.items.find(i => i.id === l.item);
  if (it && l.kind === 'agent') fx.push({ w, k: 'brief', st: it.stage, t0: clock, text: briefTag(it.brief), empty: !it.brief.length });
  if (it && ['route', 'approve', 'rollback', 'ship'].includes(l.kind)) fx.push({ w, k: l.kind, lane: it.lane, t0: clock });
  if (l.kind === 'ship') w.joy = clock + 1.6;
  fx.push({ w, k: 'log', t0: clock });
  while (fx.length > 60) fx.shift();
  if (landing) return;
  logLine(w, l);
  if (!it) return;
  if (guided && w === WORKS[0] && l.item === guideItem) {
    const key = l.kind === 'wait' ? `wait_${it.why}` : l.kind === 'agent' && it.stage === 'verify' ? 'fix' : l.kind;
    const open = l.kind === 'wait' && (it.why === 'cards' || it.why === 'approve') && (() => {
      focusOn(w, BELT[it.stage]); const mine = epoch;
      setTimeout(() => {
        const sameItem = openIt?.it === it && openIt.view === 'look';
        if (mine === epoch && !landing && it.state === 'wait' && (sameItem || !document.querySelector('dialog[open]'))) openItem(w, it);
      }, 1400);
    });
    if (GUIDE[key] && !guideSaid.has(key)) { guideSaid.add(key); say(GUIDE[key], null, open || null); }
    if (l.kind === 'ship') guided = false;
  } else if (l.kind === 'wait') say(`${w.short} ${it.id} waits at ${it.stage}. ${WHY[it.why]}`, null, null, it);
  else if (l.kind === 'rollback') say(`${w.short} ${it.id}: black smoke. The smoke test failed, and the last good release is back.`);
}

// Dialog for one item: answer its cards, approve its pull request, send it on, resume it, or just look at it.
let openIt = null;
function openItem(w, it) {
  const body = $('item-body'), dlg = $('item'), close = () => dlg.close(), sim = h('p', { className: 'note-sim' }, 'Simulation only. Nothing is sent to GitHub.');
  const acts = (...b) => h('div', { className: 'acts' }, ...b), name = `${w.short} ${it.id}`;
  const briefP = () => h('p', { className: 'brief' }, h('b', {}, 'Brief from the Map: '), it.brief.length ? it.brief.map(idLabel).join(', ') : 'nothing on the map matches.');
  let title = name, view = 'look';
  body.replaceChildren();
  if (it.why === 'cards') {
    const c = it.cards.find(x => x.answer === null), real = w === WORKS[0] && it.title === PRESETS[0].title;
    title = `Decision card ${c.id} · ${name}`; view = c.id;
    const opts = h('div', { className: 'opts' }, c.options.map((o, k) => btn([h('i', {}, 'ABC'[k]), h('span', {}, o, real && k === c.rec ? h('span', { className: 'rec' }, 'RECOMMENDED') : null)], () => {
      w.f.answer(it.id, c.id, k);
      if (it.why === 'cards') return openItem(w, it);
      body.append(h('div', {}, h('span', { className: 'stamp' }, 'ANSWERED')));
      opts.querySelectorAll('button').forEach(b => { b.disabled = true; });
      setTimeout(() => { if (openIt?.it === it && openIt.view === c.id) close(); }, reduce.matches ? 300 : 700);
    })));
    body.append(h('p', { className: 'q' }, c.q),
      h('p', {}, 'The issue leaves this case open, so a person decides. Each option is a rule the agents can build: your pick goes into the spec, and the issue carries on down the same line.'), opts,
      h('p', { className: 'note-sim' }, real ? 'From larkspur-erp specs/LFS-1/decision-cards.md, shortened. In larkspur-erp a simulated approver answered it.' : 'An example card for this game. No code gets written until every card has an answer.'), sim);
  } else if (it.why === 'approve') {
    title = `Pull request · ${name}`;
    body.append(h('p', { className: 'q' }, it.title),
      h('p', {}, `${it.lane === 'proof' ? 'Proof' : 'Test'} lane. Verify passed${it.fixes ? ` after ${it.fixes} fix ${it.fixes > 1 ? 'tries' : 'try'}` : ''}, and factory-ci passed.`),
      it.cards.length ? h('p', {}, it.cards.flatMap(c => [h('b', {}, `Decision ${c.id}: `), c.options[c.answer] ?? 'not answered', ' '])) : null, briefP(),
      it.receipt.length ? h('ul', { className: 'receipt', ariaLabel: 'Receipt' }, it.receipt.map(r => h('li', {}, h('span', {}, `Requirement ${r.id}`), h('b', {}, r.label))))
        : h('p', {}, 'Receipt: no proof was attempted. The test lane runs the repository tests.'),
      acts(btn('Not yet', close), btn('Approve', () => { w.f.approve(it.id); close(); }, 'dark')), sim);
  } else if (it.why === 'human') {
    title = `A person decides first · ${name}`;
    body.append(h('p', { className: 'q' }, it.title),
      h('p', {}, it.route.question ? 'Its title is a question, so the keyword rule sent it to the human lane.' : 'The router sent it to the human lane.'),
      h('p', {}, 'On the real factory a person runs ontofactory run with --lane test or --lane proof to send it on.'),
      acts(btn('Close the issue', () => { w.f.close(it.id); close(); }), btn('Test lane', () => { w.f.sendOn(it.id, 'test'); close(); }), btn('Proof lane', () => { w.f.sendOn(it.id, 'proof'); close(); }, 'dark')), sim);
  } else if (it.why === 'failed') {
    title = `${it.stage === 'ci' ? 'CI' : 'Verify'} failed · ${name}`;
    body.append(h('p', { className: 'q' }, it.title),
      h('p', {}, it.stage === 'verify' ? 'The fix agent used its three tries. A failed stage waits for a person.' : 'The factory-ci check failed on the pushed head. A failed stage waits for a person.'),
      acts(btn('Close the issue', () => { w.f.close(it.id); close(); }), btn('Resume the run', () => { w.f.resume(it.id); close(); }, 'dark')), sim);
  } else {
    const where = it.state === 'travel' ? `on the belt to ${it.next}` : OUT.has(it.state) ? { done: 'shipped', failed: 'rolled back', closed: 'closed' }[it.state] : `at ${it.stage}`;
    body.append(h('p', { className: 'q' }, it.title), it.body ? h('p', {}, it.body) : null,
      h('p', {}, `Lane: ${it.lane || 'not routed yet'}. Now ${where}.`), briefP(),
      h('p', { className: 'note-sim' }, `Path: ${it.path.join(' → ')}`),
      it.receipt.length ? h('ul', { className: 'receipt', ariaLabel: 'Receipt' }, it.receipt.map(r => h('li', {}, h('span', {}, `Requirement ${r.id}`), h('b', {}, r.label)))) : null,
      acts(btn('Close', close, 'dark')));
  }
  openIt = { w, it, view };
  $('item-title').textContent = title;
  if (!dlg.open) dlg.showModal();
}
$('item').addEventListener('close', () => { openIt = null; });

const factLine = x => x.kind === 'term' ? [h('b', {}, x.value), ' for ', h('code', {}, idLabel(x.target))]
  : x.kind === 'pii' ? [h('code', {}, idLabel(x.target)), ` holds personal data: ${x.value.replace('_', ' ')}`]
  : [h('code', {}, idLabel(x.target)), ' joins ', h('code', {}, idLabel(x.value))];
function decideFact(w, x, yes) {
  yes ? w.f.certify(x.key) : w.f.reject(x.key);
  if (yes && x.kind === 'term') say(`${x.value} is certified. A brief that says ${x.value.toLowerCase()} now finds ${idLabel(x.target)}.`);
  openInfo(w, 'map');
}
// The Map's panel: try a brief, and for Cedar Ridge, decide what Auto Ontology proposed.
function mapPanel(w) {
  const inp = h('input', { type: 'text', value: w.key === 'cedar' ? 'Block orders above the customer\'s credit limit' : 'Big discounts need a sales manager\'s OK', maxLength: 120, autocomplete: 'off' });
  const out = h('p', { className: 'brief' }), upd = () => { const b = briefOf(inp.value, w.f.onto); out.replaceChildren(h('b', {}, 'Brief: '), b.length ? b.map(idLabel).join(', ') : 'nothing on the map matches.'); };
  inp.addEventListener('input', upd); upd();
  const parts = [h('label', { className: 'f' }, 'Try an issue title', inp), out];
  if (w.key !== 'cedar') return parts;
  const facts = w.f.facts, open = facts.filter(x => x.status === 'proposed').length;
  return [...parts, h('h3', {}, 'From NVIDIA Auto Ontology'),
    h('p', {}, `${open} of these ${facts.length} facts wait for a person. A join or a personal-data label is confirmed when a deterministic test passes. A term never is, so it reaches a brief only after a person certifies it.`),
    h('ul', { className: 'facts' }, facts.map(x => h('li', {}, h('span', { className: 'kind' }, x.kind === 'pii' ? 'PERSONAL DATA' : x.kind.toUpperCase()), h('span', {}, ...factLine(x)),
      x.why ? h('span', { className: 'why' }, x.why) : null,
      x.status === 'proposed' ? h('span', { className: 'mini' }, btn('Reject', () => decideFact(w, x, false)), btn('Certify', () => decideFact(w, x, true), 'dark')) : h('b', { className: 'st' }, x.status)))),
    h('p', { className: 'note-sim' }, `${facts.length} of the 73 facts in the Cedar Ridge harvest, as recorded in tests/fixtures/cedar_ridge. In the research, model-proposed aliases lowered held-out hit@3 from 74.2% to 66.0%, so only a person's decision lets one reach a brief.`)];
}
function openInfo(w, key) {
  w = w || here;
  const [tag, name, text] = key === 'works' ? [w.sub, w.title, w.about] : key === 'map' && w.key === 'cedar' ? CEDAR_MAP : INFO[key];
  $('info-tag').textContent = tag; $('info-title').textContent = key === 'tower' || key === 'works' ? name : `${name} · ${w.short}`; $('info-text').textContent = text;
  const items = STAGES.includes(key) ? w.f.items.filter(i => !OUT.has(i.state) && (i.state === 'travel' ? i.next === key : i.stage === key) && !(key === 'route' && i.why === 'human'))
    : key === 'office' ? w.f.items.filter(i => i.why === 'human') : [];
  $('info-items').replaceChildren(...items.map(it => h('li', {}, btn([h('span', {}, `${it.id} ${it.title}`), h('em', {}, it.state === 'wait' ? 'waits for you' : it.state === 'travel' ? 'arriving' : 'working')], () => openItem(w, it)))));
  $('info-extra').replaceChildren(...(key === 'map' ? mapPanel(w) : []));
  openPanel('info');
}
let opener = null;
function openPanel(id) {
  const el = $(id); if (!el.hidden) return;
  opener = document.activeElement; el.hidden = false; $(`b-${id}`)?.setAttribute('aria-expanded', 'true'); el.focus({ preventScroll: true });
}
function closePanel(id) {
  const el = $(id); if (el.hidden) return;
  const inside = el.contains(document.activeElement); el.hidden = true; $(`b-${id}`)?.setAttribute('aria-expanded', 'false');
  if (inside) (opener?.isConnected && opener !== document.body ? opener : $('b-legend')).focus({ preventScroll: true });
}
function togglePanel(id) { $(id).hidden ? openPanel(id) : closePanel(id); }
document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => closePanel(b.dataset.close)));
['info', 'legend', 'log'].forEach(id => { $(id).tabIndex = -1; });

function routeText(title, body, w) {
  const r = keywordLane(title, body), why = r.question ? 'The title is a question.' : r.money.length || r.access.length
    ? [r.money.length && `Money words: ${r.money.join(', ')}.`, r.access.length && `Access words: ${r.access.join(', ')}.`].filter(Boolean).join(' ') : 'No money or access words.';
  const b = briefOf(`${title} ${body}`, w.f.onto);
  return [h('b', {}, `${r.lane.toUpperCase()} LANE`), ` from the keyword rule. ${why}`, h('br'), h('b', {}, 'BRIEF'), ` from ${w.short}'s Map: ${b.length ? b.map(idLabel).join(', ') : 'nothing matches.'}`];
}
const fileWorks = () => WORKS.find(x => x.key === $('f-works').value) || here;
function chips() {
  $('chips').replaceChildren(...fileWorks().presets.map(p => { const c = h('button', { className: 'chip', type: 'button' }, p.title); c.addEventListener('click', () => { $('f-title').value = p.title; $('f-body').value = p.body; preview(); }); return c; }));
}
function openFile() {
  $('f-works').replaceChildren(...WORKS.map(w => h('option', { value: w.key, selected: w === here }, w.title)));
  $('f-title').value = ''; $('f-body').value = ''; chips(); preview();
  $('file').showModal(); $('f-title').focus();
}
function preview() { const t = $('f-title').value.trim(); $('f-route').replaceChildren(...(t ? routeText(t, $('f-body').value, fileWorks()) : ['Type a title to see its lane and its brief.'])); }
$('f-title').addEventListener('input', preview); $('f-body').addEventListener('input', preview); $('f-works').addEventListener('change', () => { chips(); preview(); });
$('f-cancel').addEventListener('click', () => $('file').close());
$('file').addEventListener('close', () => {
  const t = $('f-title').value.trim();
  if ($('file').returnValue === 'file' && t) { const w = fileWorks(), it = w.f.file(t, $('f-body').value.trim()); here = w; say(`${w.short} ${it.id} filed. Intake takes it.`, 2.2); }
  $('file').returnValue = '';
});
function toggleStop() { stopped = !stopped; WORKS.forEach(w => { w.f.stopped = stopped; }); $('b-stop').setAttribute('aria-pressed', stopped); camDirty = true; }
function toggleApprover() {
  const on = !WORKS[0].f.approver; WORKS.forEach(w => { w.f.approver = on; }); $('b-approver').setAttribute('aria-pressed', on);
  say(on ? 'From now on a simulated sandbox approver signs each pull request that reaches approve.' : 'Approve waits for you again.', 3);
}
function toggleFull() { document.fullscreenElement ? document.exitFullscreen?.() : document.documentElement.requestFullscreen?.().catch(() => {}); }
function toggleWhole() { whole = !whole; fit(); }
let waitIx = 0;
function nextWait() {
  const ws = WORKS.flatMap(w => w.f.items.filter(i => i.state === 'wait').map(it => [w, it]));
  if (proposed()) ws.push([WORKS[1], null]);
  if (!ws.length) return say('Nothing waits for you.', 1.8);
  const [w, it] = ws[waitIx++ % ws.length];
  if (!it) { focusOn(w, SPOT.map); return openInfo(w, 'map'); }
  focusOn(w, it.why === 'human' ? SPOT.wait : BELT[it.stage]); openItem(w, it);
}
$('b-file').addEventListener('click', openFile); $('b-stop').addEventListener('click', toggleStop); $('b-approver').addEventListener('click', toggleApprover);
$('b-in').addEventListener('click', () => zoomAt(vw / 2, vh / 2, 1.25)); $('b-out').addEventListener('click', () => zoomAt(vw / 2, vh / 2, .8));
$('b-fit').addEventListener('click', toggleWhole); $('b-full').addEventListener('click', toggleFull); $('c-wait').addEventListener('click', nextWait);
$('b-legend').addEventListener('click', () => togglePanel('legend')); $('b-log').addEventListener('click', () => togglePanel('log'));
const spotOf = k => STAGES.includes(k) ? HOME[k] : SPOT[k];
$('stations').replaceChildren(
  ...WORKS.map(w => btn(w.title, () => { here = w; whole = false; fit(); openInfo(w, 'works'); })),
  btn('The whole complex', () => { whole = true; fit(); }),
  ...[...STAGES, 'map', 'graph', 'office', 'log', 'bots', 'people', 'tower'].map(k => btn(INFO[k][1], () => {
    if (k === 'tower') { whole = true; fit(); return openInfo(null, k); }
    focusOn(here, spotOf(k)); openInfo(here, k);
  })));

// ── Title screen and shifts, with an iris between them.
function iris(dir, then) {
  const el = $('iris');
  if (reduce.matches) { el.className = 'iris'; return then?.(); }
  let done = false; const once = () => { if (!done) { done = true; then?.(); } };
  el.className = `iris ${dir}`;
  el.addEventListener('animationend', once, { once: true }); el.addEventListener('animationcancel', once, { once: true });
}
let switching = false;
function start(mode) {
  if (switching) return;
  switching = true;
  iris('out', () => {
    switching = false;
    landing = mode === 'title'; guided = mode === 'guided'; here = WORKS[0]; whole = false; ptrs.clear(); drag = pinch = null;
    newFactories(landing ? { auto: true, approver: true } : { approver: false });
    document.body.classList.toggle('landing', landing); $('hero').hidden = !landing; $('hud').hidden = landing;
    document.querySelectorAll('#hero .rise').forEach(el => el.classList.remove('rise'));
    ['info', 'legend', 'log'].forEach(closePanel); document.querySelectorAll('dialog[open]').forEach(d => d.close());
    $('b-stop').setAttribute('aria-pressed', 'false'); $('b-approver').setAttribute('aria-pressed', 'false');
    if (landing) warm();
    else if (guided) guideItem = WORKS[0].f.file(PRESETS[0].title, PRESETS[0].body, { fate: { verify: 1, ci: true, smoke: true } }).id;
    else {
      WORKS[0].f.file(PRESETS[1].title, PRESETS[1].body);
      schedule = [[2, 1, 1], [4, 0, 2], [8, 1, 0], [11, 0, 8]]; // [factory minute, works, preset]
      say('Free shift in both factories. Press I to file an issue, and W to jump to what waits for you.', 3.6);
    }
    fit(); counts(); iris('in');
    $(landing ? 'go-guided' : 'b-file').focus({ preventScroll: true });
  });
}
// The title runs both factories for a while before anyone looks, so the floor is busy from the first frame.
function warm() {
  WORKS.forEach((w, k) => { for (let i = 0; i < 3; i++) w.f.file(w.presets[(i * 3 + 1 + k) % w.presets.length].title, ''); });
  for (let i = 0; i < 160; i++) WORKS.forEach(w => w.f.tick(.25));
  WORKS.forEach(w => { w.seen = w.f.log.length; for (const it of w.f.items) if (OUT.has(it.state)) w.ended.set(it.id, -Infinity); });
}
$('b-film').addEventListener('click', () => { $('film').showModal(); $('film').querySelector('video').play().catch(() => {}); });
$('film').addEventListener('close', () => $('film').querySelector('video').pause());
$('go-guided').addEventListener('click', () => start('guided'));
$('go-free').addEventListener('click', () => start('free'));
$('b-home').addEventListener('click', () => start('title'));

// ── The loop: the factories run in real time; drawings change on twos.
let last = performance.now(), uiAt = 0;
function frame(now) {
  const dt = Math.min(.1, (now - last) / 1000); last = now;
  if (!stopped) { for (const w of WORKS) w.f.tick(guided ? dt * .7 : dt); clock += dt; }
  if (landing) {
    spawnIn -= dt;
    if (spawnIn <= 0) {
      const w = WORKS[Math.random() < .6 ? 0 : 1], p = w.presets[Math.floor(Math.random() * w.presets.length)];
      if (w.f.items.filter(i => !OUT.has(i.state)).length < 6) w.f.file(p.title, p.body);
      spawnIn = 2 + Math.random() * 2.5;
    }
    if (!reduce.matches) landingCam(clock);
  } else {
    while (schedule.length && WORKS[0].f.t >= schedule[0][0]) { const [, wi, pi] = schedule.shift(), p = WORKS[wi].presets[pi]; WORKS[wi].f.file(p.title, p.body); }
  }
  for (const w of WORKS) for (; w.seen < w.f.log.length; w.seen++) { onEvent(w, w.f.log[w.seen]); camDirty = true; } // every player action logs, so STOP still redraws it
  if (camTo) {
    cam.x = lerp(cam.x, camTo.x, .16); cam.y = lerp(cam.y, camTo.y, .16); cam.z = lerp(cam.z, camTo.z, .16); keepIn();
    if (Math.abs(cam.x - camTo.x) < .5 && Math.abs(cam.y - camTo.y) < .5) camTo = null;
  }
  if (!landing && now - uiAt > 200) { uiAt = now; counts(); clockFace(); }
  captions(clock); // on the factory's clock, so a slow or throttled tab keeps captions and belt in step
  const twos = Math.floor(clock * 12);
  if (twos !== lastFrame || camDirty) { lastFrame = twos; camDirty = false; draw(reduce.matches ? 0 : twos / 12); }
  requestAnimationFrame(frame);
}

resize();
// A missing font must not stop the complex: wait for the fonts at most 2.5 s, and carry on if one fails.
await Promise.race([Promise.allSettled(['17px Limelight', '20px Shrikhand', '16px "IM Fell English SC"'].map(s => document.fonts.load(s))), new Promise(r => setTimeout(r, 2500))]);
if (!WORKS[0].f) { newFactories({ auto: true, approver: true }); warm(); fit(); } // a shift chosen while the fonts loaded keeps its factories
requestAnimationFrame(frame);
