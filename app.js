// app.js: draws ontofactory's two works with the film's ink engine (engine/), and runs the five levels and the free shift on sim.js.
import * as T from './engine/toon.js';
import { P, pieEye, fillLocal } from './engine/parts.js';
import { box3, drawBox, bot, note, signpost, mapChar } from './engine/chars.js';
import { clamp, lerp, back } from './engine/lib.js';
import { STAGES, WHY, PRESETS, CEDAR_PRESETS, LEVELS, keywordLane, createFactory, brief as briefOf, label as idLabel } from './sim.js';

const $ = id => document.getElementById(id);
const canvas = $('town'), g = T.init(canvas), S = T.S;
const reduce = matchMedia('(prefers-reduced-motion: reduce)');

// ── The complex, laid out like repotown. Each works is a district: its mill, main, stands in the middle cell of a 3 by 3
// grid, and each of the other eight cells is a lot. An issue takes a lot, and its workshop goes up there stage by stage.
// X and Z are tiles on the ground, Y is height in world units. iso() matches box3(..., { e: E, turn: 45 }).
const U = 100, E = .52, CE = Math.cos(E), SE = Math.sin(E), C45 = Math.SQRT1_2;
const CELL = 3, ROAD = 1.1, STEP = CELL + ROAD, D = 3 * CELL + 4 * ROAD, SLAB = 30;
const iso = (X, Z, Y = 0) => [(X + Z) * C45 * U, (Z - X) * C45 * SE * U - Y * CE];
const quad = (x0, z0, x1, z1) => [iso(x0, z0), iso(x1, z0), iso(x1, z1), iso(x0, z1)];
const cell = ([i, j]) => [ROAD + i * STEP, ROAD + j * STEP]; // the corner of a cell where X and Z are least
const LOTS = [[0, 0], [0, 1], [0, 2], [1, 0], [1, 2], [2, 2], [2, 1], [2, 0]]; // the cells around the mill: the Map's neighbor first, the one behind the chimney last
const at = (k, u, v) => { const [x, z] = cell(LOTS[k]); return [x + u * CELL, z + v * CELL]; }; // a point on lot k: u across X, v across Z
const MILL = [ROAD + STEP + CELL / 2, ROAD + STEP + CELL / 2], MAP = [ROAD / 2, ROAD / 2]; // the Map stands at the town's left corner, where no lot stands in front of it
const LANES = ['test', 'proof', 'human'];

// One works per app. Each has its own adapter, its own Map and its own sim factory.
const WORKS = [
  { key: 'larkspur', app: 'larkspur', name: 'LARKSPUR WORKS', title: 'Larkspur Works', short: 'Larkspur', ox: 0, oz: 0, presets: PRESETS,
    idle: ['SALES ORDER', 'DISCOUNT %', 'SALES MANAGER'],
    about: ['Frappe adapter', 'larkspur-erp is the Frappe app of Larkspur Field Supply Co., a made-up firm. Its Map comes from the app\'s own declarations.'],
    mapText: 'This Map comes from the Frappe adapter, which reads the app\'s DocType files and hooks and never runs its code. A brief is the part of the Map that an issue mentions. These are the terms it knows.' },
  { key: 'cedar', app: 'cedar', name: 'CEDAR RIDGE MILL', title: 'Cedar Ridge Mill', short: 'Cedar Ridge', ox: 16, oz: 16, presets: CEDAR_PRESETS,
    idle: ['CUST_MSTR', 'CREDIT_LMT', 'DISC_PCT'],
    about: ['SQL adapter', 'Cedar Ridge is a made-up legacy order database. Its Map comes from table and column names.'],
    mapText: 'This Map comes from the SQL adapter, so it knows only table and column names. NVIDIA Auto Ontology proposed business words for them. A word reaches a brief only after a person certifies it.' },
];
WORKS.forEach(w => { [w.x, w.y] = iso(w.ox, w.oz); });
// A district's box on screen: its slab, with room above for the mill's chimney and the back row's workshops.
const area = w => [w.x - 60, w.y - D * C45 * SE * U - 150, w.x + 2 * D * C45 * U + 60, w.y + D * C45 * SE * U + SLAB + 60];
const COMPLEX = WORKS.map(area).reduce((a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]);
const BOUNDS = [COMPLEX[0] - 300, COMPLEX[1] - 300, COMPLEX[2] + 300, COMPLEX[3] + 300];

// What each stage does. An issue's dialog says it for the stage the issue is at.
const INFO = {
  intake: 'Intake takes an issue that carries the factory:go label.',
  route: 'The router reads the issue, never the code, and picks a lane. Money or access words take the proof lane. A question goes to a person first. Everything else takes the test lane.',
  plan: 'An agent drafts the plan from its brief. In the proof lane it also writes a decision card for each case the issue left open.',
  decide: 'A person answers each decision card, and then the spec is frozen. Test-lane issues skip this stage.',
  implement: 'An agent writes the code to the spec.',
  verify: 'The tests and checks run. A failure goes to the fix agent, which gets three tries.',
  pr: 'The change becomes a pull request that carries its receipt.',
  ci: 'CI runs on the pushed change.',
  approve: 'A person approves the pull request.',
  merge: 'The change is squash-merged into main, and a belt joins its workshop to the mill.',
  deploy: 'The change is deployed.',
  smoke: 'The smoke test runs. White smoke from the mill means it passed. Black smoke means it failed, and the last good release goes back.',
};

// ── State. mode is 'title', 'level' or 'free'.
let mode = 'title', lv = 0, won = false, d1 = null, here = WORKS[0], whole = false, composing = null, pickLot = -1, folded = false, refold = false;
let clock = 0, spawnIn = 0, schedule = [];
const done = new Set(), fx = [], hits = [];
const cam = { x: 950, y: -30, z: .6 }, ZOOM = [.16, 2.4];
let vw = innerWidth, vh = innerHeight, dpr = 1, camDirty = true, camTo = null, lastFrame = -1;
const level = () => LEVELS[lv];
const levelWorks = () => WORKS.find(w => w.key === level().works);

function newFactories(stopAt = {}, opts = {}) {
  const seed = (Math.random() * 1e9) | 0;
  WORKS.forEach((w, i) => Object.assign(w, { f: createFactory({ seed: seed + i * 7919, app: w.app, stopAt: stopAt[w.key] ?? null, ...opts }),
    seen: 0, lots: LOTS.map(() => null), joy: -1, show: null, hidden: false }));
  fx.length = 0; schedule = [];
}
// In a level a works shows only what the level teaches. show is null when it shows everything.
const vis = (w, k) => !w.show || w.show.has(k);

// ── Lots. An issue takes the lot you picked, or else the first free one: an empty lot, a lot whose issue closed,
// or the oldest lot whose issue finished or parked at the end of its level, which makes room.
const OUT = new Set(['done', 'failed', 'closed']);
const vacant = it => !it || OUT.has(it.state) || it.state === 'parked';
function freeLot(w) {
  const k = w.lots.findIndex(it => !it || it.state === 'closed');
  if (k >= 0) return k;
  const old = w.lots.filter(vacant).sort((a, b) => a.n - b.n)[0];
  return old ? w.lots.indexOf(old) : -1;
}
function seat(w, it, k = freeLot(w)) { if (k >= 0) { if (w.lots[k]) w.lots[k].lot = -1; w.lots[k] = it; } it.lot = k; }

// ── Small drawing helpers
let OX = 0, OY = 0, CUR = null; // the district being drawn: its screen offset, for hit boxes
const path = pts => pts.forEach((p, i) => { const [x, y] = T.tx(p[0], p[1]); i ? g.lineTo(x, y) : g.moveTo(x, y); });
const fill = (pts, col) => { g.setTransform(1, 0, 0, 1, 0, 0); g.beginPath(); path(pts); g.closePath(); g.fillStyle = col; g.fill(); };
const measure = (() => { const m = new Map(); return (s, font) => { const k = font + s; if (!m.has(k)) { g.font = font; m.set(k, g.measureText(s).width); } return m.get(k); }; })();
const toCss = (wx, wy) => [(wx - cam.x) * cam.z + vw / 2, (wy - cam.y) * cam.z + vh / 2];
const hit = (kind, key, wx, wy, w, h) => { const [x, y] = toCss(wx + OX, wy + OY); hits.push({ kind, key, w: CUR, x0: x - w * cam.z / 2, x1: x + w * cam.z / 2, y0: y - h * cam.z, y1: y + 8 * cam.z }); };
const recent = (w, k, s) => fx.filter(e => e.w === w && e.k === k && clock - e.t0 < s).pop();
// A part pops in with an overshoot: the note when its issue is filed, the rest when the issue reaches the stage that adds them.
const pop = t0 => reduce.matches || t0 == null ? 1 : back(clamp((clock - t0) / .45));
const ix = s => STAGES.indexOf(s);
// A term as the Map's chart prints it: the field or entity name, with snake_case spelled out unless it is a legacy column name.
const termName = id => { const s = idLabel(id).split('.').pop(); return (/[a-z]/.test(s) ? s.replace(/_/g, ' ') : s).toUpperCase(); };
const fitFont = (s, w, px) => `${Math.min(px, Math.floor(px * w / measure(s, `${px}px Limelight`)))}px Limelight`;
const andList = a => a.length > 1 ? `${a.slice(0, -1).join(', ')} and ${a[a.length - 1]}` : a[0];

// A sign plate: ink with white letters, or white when it waits for you.
function plate(x, y, text, light = false, size = 24) {
  const font = `${size}px Limelight`, w = measure(text, font) + size * 1.2, h = size * 1.55;
  T.shape(T.rr(x - w / 2, y - h / 2, w, h, h * .32), { fill: light ? P.white : P.ink, lw: S.lw * .7 });
  T.text(text, x, y + size * .06, { font, fill: light ? P.ink : P.white });
}
// The mill's chimney: white smoke while a change deploys and passes its smoke test, black smoke after a rollback.
function chimney(x, y, H, t, smoke) {
  const w0 = 34, w1 = 24, top = y - H;
  T.shape([[x - w0, y], [x - w1, top], [x + w1, top], [x + w0, y]], { fill: P.dmid, shade: () => fillLocal([[x + 6, y], [x + 5, top], [x + w1 + 4, top], [x + w0 + 4, y]], P.dark) });
  for (const k of [.3, .55, .8]) T.stroke([[x - lerp(w0, w1, k), y - H * k], [x + lerp(w0, w1, k), y - H * k]], S.lw * .6);
  T.shape(T.rr(x - w1 - 8, top - 18, (w1 + 8) * 2, 22, 5), { fill: P.dark });
  if (smoke) for (let k = 0; k < 5; k++) {
    const u = (t * .3 + k / 5) % 1, a = ((smoke === 'dark' ? .85 : .9) * (1 - u)).toFixed(2);
    fill(T.ell(x + u * 150 + Math.sin(u * 7 + k) * 10, top - 34 - u * 130, 18 + u * 40, 14 + u * 30, 18), smoke === 'dark' ? `rgba(14,13,12,${a})` : `rgba(252,251,247,${a})`);
  }
}
const smoke = w => recent(w, 'rollback', 3) ? 'dark'
  : recent(w, 'ship', 3) || w.f.items.some(i => ['deploy', 'smoke'].includes(i.stage) && (i.state === 'work' || i.state === 'travel')) ? 'white' : null;

// ── A district: the slab and its roads, a paved plate per cell, the mill's yard a shade lighter.
function ground() {
  fill([iso(0, 0), iso(0, D), iso(0, D, -SLAB), iso(0, 0, -SLAB)], '#2A2926');
  fill([iso(0, D), iso(D, D), iso(D, D, -SLAB), iso(0, D, -SLAB)], '#1F1E1C');
  fill(quad(0, 0, D, D), '#55534E');
  T.shape([iso(0, 0), iso(D, 0), iso(D, D), iso(D, D, -SLAB), iso(0, D, -SLAB), iso(0, 0, -SLAB)], { lw: S.lw * .8 });
  T.stroke([iso(0, 0), iso(0, D), iso(D, D)], S.lw * .5);
  for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) {
    const [x, z] = cell([i, j]);
    T.shape(quad(x, z, x + CELL, z + CELL), { fill: i === 1 && j === 1 ? '#8E8B83' : '#76736C', lw: S.lw * .45 });
  }
}
function outline(pts) { // the thing to click: a thick white line, and the one line in the scene that boils
  S.amp = reduce.matches ? 0 : 1.5 * dpr * clamp(cam.z, .6, 1.3);
  T.shape(pts, { lw: S.lw * 1.8, line: P.white });
  S.amp = 0;
}
function belt(k) { // a merged change: a belt from its workshop to the mill
  const pts = [iso(...at(k, .5, .5)), iso(...MILL)];
  T.stroke(pts, S.lw * 5.4); T.stroke(pts, S.lw * 3.4, { line: P.mid });
}

// The mill: main. Its windows are its eyes and its door is its mouth, and it watches the lot to click.
const HALL = box3(230, 150, 230, { e: E, turn: 45 });
function mill(w, t, aim) {
  const [x, y] = iso(...MILL), to = aim >= 0 && iso(...at(aim, .5, .5));
  const lx = to ? clamp((to[0] - x) / 350, -1, 1) : 0, ly = to ? clamp((to[1] - y + (to[0] - x) * .5) / 350, -1, 1) : .3;
  chimney(...iso(MILL[0] - .9, MILL[1] - 1), 340, t, smoke(w)); // at the back left of the roof, clear of the lot behind the mill
  T.push(); T.translate(x, y);
  drawBox(HALL, { front: P.pale, left: P.light, top: P.dmid }, (n, fw, fh) => {
    if (n === 'left') {
      T.text('MAIN', 0, -fh * .6, { font: '46px Limelight', fill: P.dmid });
      for (const s of [-1, 1]) T.shape([[s * 60 - 20, fh * .8], [s * 60 + 20, fh * .8], ...T.arc(s * 60, fh * .1, 20, 22, 0, -Math.PI, 10)], { fill: P.ink });
    }
    if (n === 'front') {
      const eye = { lx, ly, type: clock < w.joy ? 'happy' : 'open', lwk: .8 };
      pieEye(-44, -fh * .3, 24, 28, { ...eye, side: 1 }); pieEye(44, -fh * .3, 24, 28, { ...eye, side: -1 });
      T.shape(T.rr(-30, fh * .2, 60, fh * .8 + 2, 12), { fill: P.ink });
    }
  }, { round: 6 });
  T.pop();
  plate(x, y - 150 * CE - 30, w.name, true, 28);
  hit('works', 'works', x, y + 90, 330, 480);
}
// The Map lights up the terms of the issue you are writing. At most three boxes on its chart.
function theMap(w, t) {
  const [x, y] = iso(...MAP), typing = composing === w ? C.title.value.trim() : '', terms = typing ? briefOf(typing, w.f.onto) : null;
  const joy = clock < w.joy, handing = recent(w, 'brief', 1.6);
  mapChar({ x, y, k: .48, open: 2, t, eyes: { lx: terms ? .3 : .15, ly: terms ? .7 : .2, type: joy ? 'happy' : 'open' },
    mouth: { type: terms ? (terms.length ? 'grin' : 'o') : handing || joy ? 'grin' : 'smile' }, chart: (W, H, x0, y0) => chart(w, terms, W, x0, y0) });
  hit('map', 'map', x, y + 64, 260, 254); // down to the ring that outlines it in level 5
}
function chart(w, terms, W, x0, y0) {
  const lit = terms?.length > 0, rows = terms ? (lit ? terms.slice(0, 3).map(termName) : ['NOTHING MATCHES']) : w.idle;
  const bw = W - 60, bh = 50, gap = 12, top = y0 + 122 + (3 - rows.length) * (bh + gap) / 2;
  rows.forEach((s, r) => {
    const by = top + r * (bh + gap);
    T.shape(T.rr(x0 + 30, by, bw, bh, 9), { fill: lit ? P.ink : terms ? P.dmid : P.white, lw: S.lw * .6 });
    T.text(s, x0 + W / 2, by + bh / 2 + 1, { font: fitFont(s, bw - 24, 26), fill: terms ? P.white : P.ink });
  });
}
// A brief from the Map to the lot whose agent is working: every agent gets a brief from the ontology.
function briefLine(b) {
  const [mx, my] = iso(...MAP), [sx, sy] = iso(...at(b.lot, .5, .5)), a = [mx, my - 185], c = [sx, sy - 80];
  const ctrl = [(a[0] + c[0]) / 2, Math.min(a[1], c[1]) - 120], m = [.25 * a[0] + .5 * ctrl[0] + .25 * c[0], .25 * a[1] + .5 * ctrl[1] + .25 * c[1]];
  const A = T.tx(...a), C2 = T.tx(...c), K = T.tx(...ctrl), alpha = 1 - clamp((clock - b.t0) / 1.6);
  g.setTransform(1, 0, 0, 1, 0, 0); g.save(); g.globalAlpha = alpha;
  g.strokeStyle = P.ink; g.lineWidth = 2.2 * dpr; g.setLineDash([3 * dpr, 7 * dpr]); g.lineCap = 'round';
  g.beginPath(); g.moveTo(A[0], A[1]); g.quadraticCurveTo(K[0], K[1], C2[0], C2[1]); g.stroke(); g.restore();
  g.globalAlpha = alpha;
  const w = measure(b.text, '18px Limelight') + 26;
  T.shape(T.rr(m[0] - w / 2, m[1] - 18, w, 34, 9), { fill: b.empty ? P.dmid : P.white, lw: S.lw * .6 });
  T.text(b.text, m[0], m[1] - 1, { font: '18px Limelight', fill: b.empty ? P.white : P.ink });
  g.globalAlpha = 1;
}

// ── What stands on a lot: the issue, and what its stage has built so far. Only a working stage moves.
const SHOPS = [90, 110, 130].map(h => box3(150, h, 150, { e: E, turn: 45 }));
const AGENT = { plan: 'PLAN', implement: 'BUILD', verify: 'CHECK' };
const NEED = { cards: it => `CARD ${it.cards.find(c => c.answer === null).id}`, approve: () => 'APPROVE', human: () => 'WHICH LANE', failed: it => `${it.stage === 'ci' ? 'CI' : 'VERIFY'} FAILED` };
const shown = (w, it) => [...it.path].reverse().find(s => vis(w, s)) ?? it.stage; // the last stage the level shows that the issue reached
function lot(w, k, it, t, list, signs) {
  const si = ix(it.stage), out = OUT.has(it.state), wait = it.state === 'wait', grown = pop(it.since);
  const [cx, cy] = iso(...at(k, .5, .5)), B = SHOPS[it.n % 3], add = (u, v, f) => list.push({ d: iso(...at(k, u, v))[1], f });
  if (out || si >= ix('implement')) { // the walls go up at implement and verify, and the scaffold comes off at the pull request
    const part = out || si > ix('pr') ? 1 : si === ix('pr') ? lerp(.7, 1, grown) : si === ix('verify') ? lerp(.35, .7, grown) : .35 * grown;
    add(.5, .5, () => { workshop(cx, cy, B, part); if (out) badge(cx, cy - B.h * CE - 30, it.state === 'done'); });
  } else if (it.why === 'cards' && vis(w, 'decide')) add(.5, .5, () => card(cx, cy, it.cards.find(c => c.answer === null).id, grown));
  else if ((it.stage === 'route' || it.why === 'human') && vis(w, 'route')) add(.5, .5, () => router(it, cx, cy, grown));
  else if (it.path.includes('plan') && !(it.stage === 'plan' && it.state === 'work')) add(.5, .5, () => briefBoard(cx, cy, it.brief, pop(it.planned)));
  if (it.state === 'work' && AGENT[it.stage] && vis(w, it.stage)) {
    const [x, y] = iso(...at(k, .38, .9));
    add(.38, .9, () => agent(x, y, it.stage === 'verify' && it.tries ? 'FIX' : AGENT[it.stage], t, grown));
  }
  if ((it.stage === 'ci' || it.stage === 'approve') && !out) {
    const [x, y] = iso(...at(k, .86, .82));
    add(.86, .82, () => lamp(x, y, it.why === 'failed' ? 'fail' : it.stage === 'ci' && it.state === 'work' ? 'run' : 'pass'));
  }
  if (out) return;
  const [nx, ny] = iso(...at(k, .1, .62)), [px, py] = iso(...at(k, 0, 1)), s = shown(w, it), behind = LOTS[k].join() === '2,0'; // the mill's name plate hangs at the front corner of the lot behind it, so that lot's plate sits higher
  add(.1, .62, () => issue(w, it, nx, ny, t));
  signs.push(() => plate(px, behind ? py - 50 : py + 20, wait ? NEED[it.why](it) : s === 'pr' ? 'PULL REQUEST' : s.toUpperCase(), wait));
}
function workshop(x, y, B, part) {
  const hw = B.w / 2 + 10, hd = B.d / 2 + 10, H = B.h + 14, up = part < 1;
  T.push(); T.translate(x, y);
  if (up) T.stroke([B.pr(hw, 0, -hd), B.pr(hw, H, -hd)], S.lw * .7); // the scaffold's back pole
  if (part > .02) drawBox(up ? box3(B.w, B.h * part, B.d, { e: E, turn: 45 }) : B, { front: P.white, left: P.pale, top: P.light }, up ? null : (n, fw, fh) => {
    if (n === 'front') T.shape(T.rr(-17, fh - 52, 34, 54, 6), { fill: P.dmid });
    if (n === 'left') T.shape(T.rr(-30, -fh * .5, 60, fh * .55, 5), { fill: P.ink });
  }, { round: 5 });
  if (up) {
    for (const [X, Z] of [[-hw, -hd], [hw, hd], [-hw, hd]]) T.stroke([B.pr(X, 0, Z), B.pr(X, H, Z)], S.lw * .7);
    for (const Y of [H * .45, H]) T.stroke([B.pr(-hw, Y, -hd), B.pr(-hw, Y, hd), B.pr(hw, Y, hd)], S.lw * .6);
  }
  T.pop();
}
function badge(x, y, ok) { // a shipped workshop gets a check, a rolled-back one a cross
  T.shape(T.ell(x, y, 17, 17, 18), { fill: ok ? P.ink : P.dmid, lw: S.lw * .7 });
  if (ok) T.stroke([[x - 8, y + 1], [x - 2, y + 7], [x + 9, y - 7]], S.lw * 1.1, { line: P.white });
  else for (const s of [-1, 1]) T.stroke([[x - 7, y - 7 * s], [x + 7, y + 7 * s]], S.lw * 1.1, { line: P.white });
}
function card(x, y, id, k) { // a decision card waits for a person
  T.push(); T.translate(x, y); T.scale(k);
  T.stroke([[0, 0], [0, -56]], S.lw * 1.1);
  T.rotate(-.06);
  T.shape(T.rr(-50, -176, 100, 124, 12), { fill: P.white, lw: S.lw * .9 });
  T.text('?', 0, -124, { font: '66px Shrikhand', fill: P.ink }); T.text(id, 0, -70, { font: '19px Limelight', fill: P.dmid });
  T.pop();
}
function router(it, x, y, k) { // the router's signpost reads the issue, then points the lane it picked
  const ext = it.lane ? LANES.map(l => l === it.lane ? 1.15 : .3) : [.85, .85, .85];
  signpost({ x, y, k: .34 * k, ext, glasses: it.lane ? 0 : 1, eyes: { lx: .2, ly: .45 }, mouth: { type: it.lane ? 'grin' : 'o' } });
}
function briefBoard(x, y, ids, k) { // the brief the plan agent got from the Map
  const rows = ids.length ? ids.slice(0, 3).map(termName) : ['NOTHING MATCHES'], bw = 200, bh = 30, gap = 7, h = rows.length * (bh + gap) + 40, top = -56 - h;
  T.push(); T.translate(x, y); T.scale(k);
  for (const s of [-1, 1]) T.stroke([[s * 64, 0], [s * 64, -60]], S.lw * .9);
  T.shape(T.rr(-bw / 2 - 12, top, bw + 24, h, 10), { fill: P.paper, lw: S.lw * .8 });
  T.text('BRIEF', 0, top + 17, { font: '15px Limelight', fill: P.dmid });
  rows.forEach((s, r) => {
    const by = top + 32 + r * (bh + gap);
    T.shape(T.rr(-bw / 2, by, bw, bh, 7), { fill: ids.length ? P.ink : P.dmid, lw: S.lw * .5 });
    T.text(s, 0, by + bh / 2 + 1, { font: fitFont(s, bw - 16, 19), fill: P.white });
  });
  T.pop();
}
function agent(x, y, label, t, k) { // an agent at work, its fists going on twos
  const s = reduce.matches ? 0 : Math.sin(t * 9) > 0 ? 1 : -1;
  bot({ x, y, k: .62 * k, t, label, turn: 18, key: t * 12, eyes: { lx: .5, ly: .1 }, mouth: { type: 'grin' },
    armL: { x: -26, y: -66 + s * 7, hand: 'fist', front: true, bend: 14 }, armR: { x: 26, y: -66 - s * 7, hand: 'fist', front: true, bend: -14 } });
}
function lamp(x, y, state) { // CI's lamp blinks while CI runs, stays lit when CI passed and goes dark when it failed
  const on = state === 'pass' || state === 'run' && (reduce.matches || Math.floor(clock * 2) % 2);
  T.stroke([[x, y], [x, y - 64]], S.lw * .9);
  T.shape(T.rr(x - 14, y - 108, 28, 46, 8), { fill: P.ink });
  T.shape(T.ell(x, y - 85, 9, 9, 12), { fill: on ? P.white : P.dark, stroke: false });
  if (state === 'fail') T.text('!', x, y - 84, { font: '20px Shrikhand', fill: P.white });
}
function issue(w, it, x, y, t) { // the issue: it waves when it waits for you
  const wait = it.state === 'wait', happy = it.state === 'parked' && it.brief.length > 0, lost = it.state === 'parked' && !happy;
  const wave = wait && !reduce.matches ? Math.sin(t * 9) * 4 : 0;
  note({ x, y, k: .8 * pop(it.born), t, tag: it.lane && vis(w, 'route') ? it.lane.toUpperCase() : 'GO', tagSwing: 0,
    eyes: happy ? { type: 'happy' } : { lx: .2, ly: .25, type: wait ? 'wide' : 'open' },
    mouth: { type: it.why === 'failed' ? 'wavy' : wait || lost ? 'o' : 'smile', open: .45 },
    armL: { x: -48, y: -38, hand: 'open', bend: 8 },
    armR: wait ? { x: 46, y: -118 + wave, hand: 'wave', bend: -10 } : { x: 48, y: -38, hand: 'open', bend: -8 },
    lines: (x0, y0, nw, nh) => T.text(it.id, -2, y0 + nh * .88, { font: '15px Limelight', fill: P.ink }) });
  if (!wait) return;
  const by = y - 112;
  T.shape(T.ell(x + 50, by, 15, 15, 16), { fill: P.white, lw: S.lw * .7 });
  T.shape([[x + 39, by + 11], [x + 33, by + 22], [x + 46, by + 13]], { fill: P.white, lw: S.lw * .6 });
  T.text('!', x + 50, by + 1, { font: '22px Shrikhand', fill: P.ink });
}

// The one lot to click: the lot you write to, else one whose issue waits for you, else a free lot while the level wants
// an issue and none of its issues is still on the move.
const needsMap = () => level().id === 'auto' && !levelWorks().f.facts.some(x => x.status === 'certified');
const busy = w => w.f.items.some(i => i.state === 'work' || i.state === 'travel');
function target(w) {
  if (mode === 'title' || won) return -1;
  if (composing) return composing === w ? pickLot : -1;
  const k = w.lots.findIndex(it => it?.state === 'wait');
  if (k >= 0) return k;
  if (!writes() || (mode === 'free' ? w !== here : w !== levelWorks() || needsMap() || busy(w))) return -1;
  return freeLot(w);
}
function district(w, t) {
  CUR = w; OX = w.x; OY = w.y;
  T.push(); T.translate(w.x, w.y);
  for (const it of w.f.items) if (it.lot === undefined) seat(w, it);
  ground();
  const aim = target(w), list = [], signs = [];
  if (aim >= 0) { const [x, z] = at(aim, 0, 0), m = .1; outline(quad(x - m, z - m, x + CELL + m, z + CELL + m)); }
  else if (mode === 'level' && !won && w === levelWorks() && needsMap()) outline(T.ell(...iso(...MAP), 130, 64, 28)); // level 5 starts at the Map
  w.lots.forEach((it, k) => { if (it && it.state !== 'closed' && ix(it.stage) >= ix('merge')) belt(k); });
  list.push({ d: iso(...MILL)[1], f: () => mill(w, t, aim) }, { d: iso(...MAP)[1], f: () => theMap(w, t) });
  w.lots.forEach((it, k) => { if (it && it.state !== 'closed') lot(w, k, it, t, list, signs); });
  list.sort((a, b) => a.d - b.d).forEach(o => o.f());
  signs.forEach(f => f());
  const b = recent(w, 'brief', 1.6);
  if (b && b.lot >= 0) briefLine(b);
  // The lots' hits go in after the mill's and the Map's, so a lot you can write to wins where their boxes reach over it.
  // The outlined lot takes the click even when an old workshop or a parked issue still stands on it.
  const free = mode !== 'title' && writes() && (mode === 'free' || w === levelWorks());
  w.lots.forEach((it, k) => {
    const [x, y] = iso(...at(k, .5, .5));
    if (it && it.state !== 'closed' && !(k === aim && vacant(it))) hit('item', it.id, x, y + 150, 300, 365);
    else if (free) hit('lot', k, x, y + 105, 300, 210);
  });
  T.pop();
}

// ── One drawing. Called on twos (12 a second), and on every frame while the camera moves.
const inView = (x0, y0, x1, y1) => { const hw = vw / 2 / cam.z, hh = vh / 2 / cam.z; return x1 > cam.x - hw && x0 < cam.x + hw && y1 > cam.y - hh && y0 < cam.y + hh; };
function draw(t) {
  hits.length = 0;
  T.frame(t, { amp: 0 }); // the scene stands still: the outline of the lot to click is the one line that boils
  S.lw = 3.1 * Math.pow(clamp(cam.z, .3, 1.6), .7); S.lwScale = dpr;
  g.setTransform(1, 0, 0, 1, 0, 0); g.fillStyle = P.dark; g.fillRect(0, 0, canvas.width, canvas.height);
  T.setM([cam.z * dpr, 0, 0, cam.z * dpr, (vw / 2 - cam.x * cam.z) * dpr, (vh / 2 - cam.y * cam.z) * dpr]);
  for (const w of WORKS) if (!w.hidden && inView(...area(w))) district(w, t);
  CUR = null; OX = OY = 0;
}

// ── Camera
function resize() {
  vw = innerWidth; vh = innerHeight; dpr = Math.min(1.5, devicePixelRatio || 1);
  canvas.width = Math.round(vw * dpr); canvas.height = Math.round(vh * dpr); camDirty = true;
}
// The part of the screen the town can use: below the tools and above the composer. On a phone the guide spans the top, so below it too.
function room() {
  const r = [12, 72, vw - 12, vh - 12];
  if (vw <= 720) r[1] = Math.max(64, $('guide').getBoundingClientRect().bottom + 10);
  if (composing) r[3] = $('compose').getBoundingClientRect().top - 10;
  return r;
}
function aim(box, zmax) {
  const r = room(), z = clamp(Math.min((r[2] - r[0]) / (box[2] - box[0]), (r[3] - r[1]) / (box[3] - box[1])), ZOOM[0], zmax);
  return { z, x: (box[0] + box[2]) / 2 - ((r[0] + r[2]) / 2 - vw / 2) / z, y: (box[1] + box[3]) / 2 - ((r[1] + r[3]) / 2 - vh / 2) / z };
}
// While you write: the Map and the lot the issue will take, so both are in view as the Map reacts.
function writeBox(w) {
  const [mx, my] = iso(...MAP), [lx, ly] = pickLot >= 0 ? iso(...at(pickLot, .5, .5)) : [mx, my];
  return [w.x + Math.min(mx - 110, lx - 220), w.y + Math.min(my - 200, ly - 160), w.x + Math.max(mx + 110, lx + 220), w.y + Math.max(my + 20, ly + 130)];
}
// A phone is too narrow to read a whole district, so a level frames the part it plays on: the Map, its first three lots and the mill.
function playBox(w) {
  const [mx] = iso(...MAP), [cx, cy] = iso(...MILL), [, by] = iso(...at(2, 0, 1));
  return [w.x + mx - 110, w.y + cy - 400, w.x + cx + 170, w.y + by + 50];
}
// The title pans slowly along the complex, to the right of the hero text.
function landingCam(c) {
  const z = clamp(Math.min(vw / (COMPLEX[2] - COMPLEX[0] + 80), (vh - 170) / (COMPLEX[3] - COMPLEX[1] + 60)) * 1.7, ZOOM[0], 1);
  const half = vw / z / 2, lo = COMPLEX[0] + half - (vw > 720 ? vw * .22 / z : 0), hi = COMPLEX[2] - half;
  cam.z = z; cam.x = hi > lo ? lerp(lo, hi, .5 - .5 * Math.cos(c * .05)) : (COMPLEX[0] + COMPLEX[2]) / 2; cam.y = (COMPLEX[1] + COMPLEX[3]) / 2; camDirty = true;
}
function fit(now) {
  if (mode === 'title') return landingCam(reduce.matches ? 0 : clock);
  const w = composing || here;
  const box = composing ? writeBox(w) : mode === 'free' && whole ? COMPLEX : mode === 'level' && vw <= 720 ? playBox(w) : area(w);
  camTo = aim(box, composing ? 1.6 : 1.4);
  if (now || reduce.matches) { Object.assign(cam, camTo); camTo = null; }
  camDirty = true;
}
function keepIn() { cam.x = clamp(cam.x, BOUNDS[0], BOUNDS[2]); cam.y = clamp(cam.y, BOUNDS[1], BOUNDS[3]); cam.z = clamp(cam.z, ZOOM[0], ZOOM[1]); camDirty = true; }
function zoomAt(px, py, k) {
  const z = clamp(cam.z * k, ZOOM[0], ZOOM[1]), wx = (px - vw / 2) / cam.z + cam.x, wy = (py - vh / 2) / cam.z + cam.y;
  cam.z = z; cam.x = wx - (px - vw / 2) / z; cam.y = wy - (py - vh / 2) / z; camTo = null; keepIn();
}
function focusOn(w, k) { here = w; whole = false; const [x, y] = iso(...(k >= 0 ? at(k, .5, .5) : MILL)); camTo = { x: x + w.x, y: y + w.y - 60, z: Math.max(cam.z, .9) }; }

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
canvas.addEventListener('wheel', e => { e.preventDefault(); if (mode !== 'title') zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * .0015)); }, { passive: false });
function pick(x, y) {
  const inside = h => x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1;
  for (let i = hits.length - 1; i >= 0; i--) if (hits[i].kind === 'item' && inside(hits[i])) return hits[i];
  for (let i = hits.length - 1; i >= 0; i--) if (inside(hits[i])) return hits[i];
  return null;
}
function click(x, y) {
  if (mode === 'title') return;
  const hh = pick(x, y); if (!hh) return;
  if (hh.w && (mode === 'free' || hh.w === levelWorks())) here = hh.w; // a level writes only to its own works
  if (hh.kind === 'item') { const it = hh.w.f.items.find(i => i.id === hh.key); if (it) openItem(hh.w, it); }
  else if (hh.kind === 'lot') compose(hh.w, hh.key);
  else openInfo(hh.w, hh.key);
}
addEventListener('keydown', e => {
  if (mode === 'title' || e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.('input, select') || document.querySelector('dialog[open]')) return;
  const k = e.key.toLowerCase(), pan = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] }[k];
  if (pan) { cam.x += pan[0] * 80 / cam.z; cam.y += pan[1] * 80 / cam.z; camTo = null; keepIn(); }
  else if (k === 'i' && writes()) compose(here); else if (k === 'w') nextWait(); else if (k === '0') fitView();
  else if (k === '+' || k === '=') zoomAt(vw / 2, vh / 2, 1.2); else if (k === '-' || k === '_') zoomAt(vw / 2, vh / 2, 1 / 1.2);
  else if (k === 'escape') { if (composing) closeCompose(); else ['info', 'levels'].forEach(closePanel); }
  else return;
  e.preventDefault();
});
addEventListener('resize', () => { resize(); fit(true); });

// ── Page bits
function h(tag, props = {}, ...kids) { const el = Object.assign(document.createElement(tag), props); el.append(...kids.flat().filter(k => k != null && k !== false)); return el; }
function btn(label, onClick, cls = '') { const b = h('button', { className: `btn ${cls}`, type: 'button' }, label); b.addEventListener('click', onClick); return b; }

// The guide card: what the Map says, and the one or two things you can do next. It folds to the Map's face, and a new
// line in a level opens it again, or opens it when the composer closes. While it is folded, a pill by the tools names the step.
let said = '', actKey = '';
function tell(text) { if (text !== said) { said = text; $('g-say').textContent = text; if (mode === 'level') { if (composing) refold = false; else fold(false); } } }
// Only a phone's town sits below the guide, so only there does folding move the camera.
function fold(on) { if (on === folded) return; folded = on; $('guide').classList.toggle('folded', on); $('g-fold').setAttribute('aria-expanded', String(!on)); if (vw <= 720) fit(); }
$('g-fold').addEventListener('click', () => fold(!folded));
function heading() { $('g-level').textContent = mode === 'free' ? 'Free shift' : `Level ${lv + 1} of ${LEVELS.length} · ${level().title}${won ? ' · done' : ''}`; }
const writes = () => mode === 'free' || ['brief', 'lanes', 'auto'].includes(level().id);
const waiting = () => WORKS.reduce((n, w) => n + (w.hidden ? 0 : w.f.items.filter(i => i.state === 'wait').length), 0);
const ASK = { cards: it => `Answer card ${it.cards.find(c => c.answer === null).id}`, approve: () => 'Review the pull request', human: () => 'Pick a lane', failed: () => 'See what failed' };
function actions() {
  if (won) return lv < LEVELS.length - 1 ? [[`Next: ${LEVELS[lv + 1].title}`, () => start('level', lv + 1)]] : [['Free shift', () => start('free')], ['Back to the title', () => start('title'), 'quiet']];
  const write = ['Write an issue', () => compose(here)];
  if (mode === 'free') { const n = waiting(); return n ? [write, [`${n} waiting`, nextWait, 'quiet']] : [write]; }
  const w = levelWorks(), waits = () => w.f.items.find(i => i.state === 'wait'), it = waits();
  const open = it && [ASK[it.why](it), () => { const x = waits(); if (x) openItem(w, x); }]; // whatever waits when you click
  if (level().id === 'auto' && !w.f.facts.some(x => x.status === 'certified')) return [['Open the Map', () => openInfo(w, 'map')], [...write, 'quiet']];
  if (!writes()) return open ? [open] : [];
  return open ? [write, [...open, 'quiet']] : [write];
}
function step() {
  if (mode === 'title') return '';
  if (won) return 'Level done';
  if (composing) return 'Write the issue';
  const ws = mode === 'free' ? WORKS : [levelWorks()], it = ws.flatMap(w => w.f.items).find(i => i.state === 'wait');
  if (it) return ASK[it.why](it);
  if (mode === 'free') return 'Pick a lot';
  if (needsMap()) return 'Open the Map';
  if (busy(ws[0])) return 'Agents at work';
  return writes() ? 'Pick a lot' : '';
}
function showActs() {
  const list = mode === 'title' ? [] : actions(), key = list.map(a => a[0]).join('|'), s = step();
  if ($('g-step').textContent !== s) $('g-step').textContent = s;
  if (key === actKey) return;
  actKey = key; $('g-acts').replaceChildren(...list.map(([label, fn, cls]) => btn(label, fn, cls)));
}
// The guide's face: the folded Map, drawn into the card's own canvas when its mood changes.
let faceMood = null;
// A still drawing on a small canvas of its own, with no line boil, and then back to the town's canvas.
function still(c, lw, draw) {
  const keep = [S.lw, S.lwScale];
  T.init(c).clearRect(0, 0, c.width, c.height); T.frame(0, { amp: 0 }); S.lw = lw; S.lwScale = 1;
  draw(c); T.init(canvas); [S.lw, S.lwScale] = keep;
}
function portrait(happy) {
  if (faceMood === happy) return;
  faceMood = happy;
  still($('g-face'), 3, () => mapChar({ x: 50, y: 100, k: .42, open: 0, t: 0, eyes: { type: happy ? 'happy' : 'open', lx: .2, ly: .1 }, mouth: { type: happy ? 'beam' : 'smile' },
    armL: { x: -64, y: -64, hand: 'open', bend: -10 }, armR: { x: 74, y: -156, hand: 'wave', bend: 10 } }));
}

// What the guide says as the level's issue moves: a line, or null to keep the one on the card.
const LANE_SAYS = {
  test: () => 'Test lane: no money or access words, so the repository tests check it.',
  proof: r => `Proof lane: it says ${andList([...r.money, ...r.access])}. A change to money or access gets a spec and proofs.`,
  human: () => 'Human lane: the title is a question, so a person decides first.',
};
function hint(id, kind, it, w) {
  if (kind === 'file') return id === 'brief' ? 'Intake takes the issue. Next the plan agent asks the Map for a brief.' : null;
  if (kind === 'route' && id !== 'brief') {
    const line = LANE_SAYS[it.lane](it.route), left = LANES.filter(l => !w.f.items.some(i => i.lane && i.route.lane === l));
    return id === 'lanes' && left.length ? `${line} Still to try: ${andList(left)}.` : line;
  }
  if (kind === 'agent' && it.stage === 'plan' && !it.brief.length) return id === 'auto'
    ? "Nothing on Cedar Ridge's Map matched, so the brief is empty. Certify the words your issue uses, then file it again."
    : 'Nothing in that issue matched the Map, so the plan agent got an empty brief. Try words like order, invoice, discount or manager.';
  if (kind === 'agent' && it.stage === 'verify') return 'A check failed. The fix agent gets up to three tries.';
  if (kind === 'wait' && it.why === 'cards') { const c = it.cards.find(x => x.answer === null); return `Card ${c.id} asks: ${c.q} Any answer works. The agents build the one you pick.`; }
  if (kind === 'card') return 'Your answer is now a rule in the spec. The spec is frozen, and only now does an agent write code.';
  if (kind === 'wait' && it.why === 'approve') return 'CI passed, and the pull request waits for you. Check what it carries, then approve it.';
  if (kind === 'approve') return 'Merging, deploying, then the smoke test.';
  return null;
}
const briefTag = b => b.length ? `${termName(b[0])}${b.length > 1 ? ` +${b.length - 1}` : ''}` : 'NOTHING MATCHES';
function onEvent(w, l) {
  const it = l.item && w.f.items.find(i => i.id === l.item);
  if (it && l.kind === 'file') it.born = clock;
  if (it && l.kind === 'stage') it.since = clock;
  if (it && l.kind === 'agent') { fx.push({ w, k: 'brief', lot: it.lot, t0: clock, text: briefTag(it.brief), empty: !it.brief.length }); if (it.stage === 'plan') it.planned = clock; }
  if (it && (l.kind === 'rollback' || l.kind === 'ship')) fx.push({ w, k: l.kind, t0: clock });
  if (l.kind === 'ship') w.joy = clock + 1.6;
  while (fx.length > 60) fx.shift();
  if (!it || mode === 'title') return;
  if (mode === 'free') {
    if (l.kind === 'wait') tell(`${w.short} ${it.id} waits at ${it.stage}. ${WHY[it.why]}`);
    else if (l.kind === 'rollback') tell(`${w.short} ${it.id}: black smoke. The smoke test failed, and the last good release is back.`);
    return;
  }
  if (w !== levelWorks() || won) return;
  // Level 1 has no office yet, so an issue phrased as a question goes straight on.
  if (l.kind === 'wait' && it.why === 'human' && !vis(w, 'office')) return w.f.sendOn(it.id, it.route.money.length || it.route.access.length ? 'proof' : 'test');
  const line = hint(level().id, l.kind, it, w);
  if (line) tell(line);
}
function levelDone() {
  const w = levelWorks();
  won = true; done.add(lv); w.joy = clock + 2.4;
  if (level().id === 'card') d1 = w.f.items.find(i => i.cards.length)?.cards[0].answer ?? null; // level 4 ships the rule you chose
  tell(level().done); heading(); portrait(true); showActs();
  if (!composing) $('g-acts').querySelector('button')?.focus({ preventScroll: true }); // never out of an issue you are writing
}

// Dialog for one item: answer its card, approve its pull request, send it on, resume it, or just look at it.
let openIt = null;
function openItem(w, it) {
  const body = $('item-body'), dlg = $('item'), close = () => dlg.close(), acts = (...b) => h('div', { className: 'acts' }, ...b);
  const briefP = () => h('p', { className: 'brief' }, h('b', {}, 'Brief from the Map: '), it.brief.length ? it.brief.map(idLabel).join(', ') : 'nothing on the Map matches.');
  let title = `${w.short} ${it.id}`, view = 'look';
  body.replaceChildren();
  if (it.why === 'cards') {
    const c = it.cards.find(x => x.answer === null), real = w === WORKS[0] && it.title === PRESETS[0].title;
    title = `Decision card ${c.id}`; view = c.id;
    const opts = h('div', { className: 'opts' }, c.options.map((o, k) => btn([h('i', {}, 'ABC'[k]), h('span', {}, o, k === c.rec ? h('span', { className: 'rec' }, 'RECOMMENDED') : null)], () => {
      w.f.answer(it.id, c.id, k);
      if (it.why === 'cards') return openItem(w, it);
      body.append(h('div', {}, h('span', { className: 'stamp' }, 'ANSWERED')));
      opts.querySelectorAll('button').forEach(b => { b.disabled = true; });
      setTimeout(() => { if (openIt?.it === it && openIt.view === c.id) close(); }, reduce.matches ? 300 : 700);
    })));
    body.append(h('p', { className: 'q' }, c.q),
      h('p', {}, 'The issue leaves this case open, so a person decides. Any answer works: the agents build the rule you pick.'), opts,
      h('p', { className: 'note-sim' }, real ? 'Card D1 from larkspur-erp specs/LFS-1/decision-cards.md, shortened.' : 'No code gets written until every card has an answer.'));
  } else if (it.why === 'approve') {
    title = `Pull request ${it.id}`;
    const n = {}; for (const r of it.receipt) n[r.label] = (n[r.label] || 0) + 1;
    body.append(h('p', { className: 'q' }, it.title),
      h('ul', { className: 'checks', ariaLabel: 'Checks' },
        it.cards.map(c => h('li', {}, `Decision ${c.id}: ${c.options[c.answer] ?? 'not answered'}`)),
        h('li', {}, `Verify passed${it.fixes ? ` after ${it.fixes} fix ${it.fixes > 1 ? 'tries' : 'try'}` : ''}.`),
        h('li', {}, it.receipt.length ? `Receipt for ${it.receipt.length} requirements: ${Object.entries(n).map(([k, c]) => `${c} ${k}`).join(', ')}.` : 'Test lane: the repository tests ran, and no proof was attempted.'),
        h('li', {}, 'factory-ci passed.')),
      briefP(), acts(btn('Not yet', close), btn('Approve', () => { w.f.approve(it.id); close(); }, 'dark')));
  } else if (it.why === 'human') {
    title = 'A person decides first';
    body.append(h('p', { className: 'q' }, it.title),
      h('p', {}, 'The title is a question, so the router sent it to a person. Send it on in a lane, or close it.'),
      acts(btn('Close the issue', () => { w.f.close(it.id); close(); }), btn('Test lane', () => { w.f.sendOn(it.id, 'test'); close(); }), btn('Proof lane', () => { w.f.sendOn(it.id, 'proof'); close(); }, 'dark')));
  } else if (it.why === 'failed') {
    title = `${it.stage === 'ci' ? 'CI' : 'Verify'} failed`;
    body.append(h('p', { className: 'q' }, it.title),
      h('p', {}, it.stage === 'verify' ? 'The fix agent used its three tries. A failed stage waits for a person.' : 'The factory-ci check failed. A failed stage waits for a person.'),
      acts(btn('Close the issue', () => { w.f.close(it.id); close(); }), btn('Resume the run', () => { w.f.resume(it.id); close(); }, 'dark')));
  } else {
    const where = it.state === 'travel' ? `on the way to ${it.next}` : it.state === 'parked' ? `parked at ${it.stage}, where this level ends` : OUT.has(it.state) ? { done: 'shipped', failed: 'rolled back', closed: 'closed' }[it.state] : `at ${it.stage}`;
    const lane = vis(w, 'route') ? (it.lane ? `${it.lane[0].toUpperCase()}${it.lane.slice(1)} lane. ` : 'Not routed yet. ') : '';
    body.append(...[h('p', { className: 'q' }, it.title), h('p', {}, `${lane}Now ${where}.`), !OUT.has(it.state) && h('p', {}, INFO[it.state === 'travel' ? it.next : it.stage]),
      briefP(), acts(btn('Close', close, 'dark'))].filter(Boolean));
  }
  openIt = { w, it, view };
  $('item-title').textContent = title;
  if (!dlg.open) dlg.showModal();
}
$('item').addEventListener('close', () => { openIt = null; });

const factLine = x => x.kind === 'term' ? [h('b', {}, x.value), ' for ', h('code', {}, idLabel(x.target))]
  : x.kind === 'pii' ? [h('code', {}, idLabel(x.target)), ` holds personal data: ${x.value.replace('_', ' ')}`]
  : [h('code', {}, idLabel(x.target)), ' joins ', h('code', {}, idLabel(x.value))];
const factSays = (x, yes) => x.kind === 'term'
  ? yes ? `${x.value} is certified. A brief that says ${x.value.toLowerCase()} now finds ${termName(x.target)}.` : `Rejected. No brief will use ${x.value}.`
  : x.kind === 'join' ? yes ? 'Certified. The Map now links those two columns.' : `Rejected. ${x.why}`
  : yes ? 'Certified. The Map now marks that column as personal data.' : 'Rejected. The column stays unmarked.';
function decideFact(w, x, yes) {
  yes ? w.f.certify(x.key) : w.f.reject(x.key);
  tell(factSays(x, yes));
  openInfo(w, 'map'); $('info').focus({ preventScroll: true });
}
// The Map's panel. Larkspur lists the terms it knows. Cedar Ridge lists what Auto Ontology proposed, for you to decide.
function mapPanel(w) {
  if (w.key !== 'cedar') return [h('div', { className: 'knows' }, w.f.onto.map(c => h('span', {}, idLabel(c.id).split('.').pop().replace(/_/g, ' '))))];
  const open = x => x.status === 'proposed', facts = [...w.f.facts].sort((a, b) => open(b) - open(a) || (b.kind === 'term') - (a.kind === 'term'));
  return [h('ul', { className: 'facts' }, facts.map(x => h('li', {}, h('span', { className: 'kind' }, x.kind === 'pii' ? 'PERSONAL DATA' : x.kind.toUpperCase()), h('span', {}, ...factLine(x)),
      open(x) && x.why ? h('span', { className: 'why' }, x.why) : null,
      open(x) ? h('span', { className: 'mini' }, btn('Reject', () => decideFact(w, x, false)), btn('Certify', () => decideFact(w, x, true), 'dark')) : h('b', { className: 'st' }, x.status)))),
    h('p', { className: 'note-sim' }, `${w.f.facts.length} of the 73 facts that Auto Ontology harvested from Cedar Ridge in ontofactory's tests. In ontofactory's research, the model's words used unchecked lowered how often a brief found the right term, from 74.2% to 66.0%. So a person decides.`)];
}
// The panel for the mill (key 'works') or the Map (key 'map').
function openInfo(w, key) {
  w = w || here;
  const [tag, name, text] = key === 'works' ? [w.about[0], w.title, `${w.about[1]} The mill in the middle is main. A belt joins it to each workshop whose change merged.`]
    : ['The ontology', `${w.short}'s Map`, w.mapText];
  $('info-tag').textContent = tag; $('info-title').textContent = name; $('info-text').textContent = text;
  $('info-extra').replaceChildren(...(key === 'map' ? mapPanel(w) : []));
  openPanel('info');
}
// The levels panel: the five levels and the free shift. A check marks a level you finished.
function levelsList() {
  const row = (n, title, sub, on, go) => { const b = btn([h('span', { className: 'n' }, n), h('span', { className: 'lv' }, title, h('small', {}, sub))], () => { closePanel('levels'); go(); }); if (on) b.setAttribute('aria-current', 'true'); return h('li', {}, b); };
  $('lv-list').replaceChildren(...LEVELS.map((L, i) => row(done.has(i) ? '✓' : String(i + 1), L.title, L.goal, mode === 'level' && lv === i, () => start('level', i))),
    row('F', 'Free shift', 'Both mills, every stage', mode === 'free', () => start('free')));
}
let opener = null;
function openPanel(id) {
  const el = $(id);
  ['info', 'levels'].filter(x => x !== id).forEach(closePanel);
  if (composing) closeCompose();
  if (!el.hidden) return;
  opener = document.activeElement; el.hidden = false; $(`b-${id}`)?.setAttribute('aria-expanded', 'true'); el.focus({ preventScroll: true });
}
function closePanel(id) {
  const el = $(id); if (el.hidden) return;
  const inside = el.contains(document.activeElement); el.hidden = true; $(`b-${id}`)?.setAttribute('aria-expanded', 'false');
  if (inside) (opener?.isConnected && opener !== document.body ? opener : $('b-levels')).focus({ preventScroll: true });
}
document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => closePanel(b.dataset.close)));
['info', 'levels'].forEach(id => { $(id).tabIndex = -1; });

// ── The composer: a sheet at the bottom. It writes to one lot, and as you type the Map lights up its terms.
const C = { form: $('compose'), title: $('c-title'), works: $('c-works'), chips: $('c-chips'), read: $('c-read') };
const BUSY = 'Every lot is busy. A lot frees up when its issue finishes or closes.';
function compose(w, k = freeLot(w)) {
  if (k < 0) return tell(BUSY);
  ['info', 'levels'].forEach(closePanel);
  if (!composing) refold = folded;
  composing = here = w; pickLot = k; C.form.hidden = false; document.body.classList.add('composing'); fold(true);
  C.works.hidden = mode !== 'free';
  if (mode === 'free') C.works.replaceChildren(...WORKS.map(x => h('option', { value: x.key, selected: x === w }, x.title)));
  chips(); readout(); C.title.focus(); fit();
}
function closeCompose() {
  if (!composing) return;
  const inside = C.form.contains(document.activeElement);
  composing = null; pickLot = -1; C.form.hidden = true; document.body.classList.remove('composing'); fold(refold); fit();
  if (inside) ((!folded && $('g-acts').querySelector('button')) || $('g-fold')).focus({ preventScroll: true });
}
function chips() {
  const list = mode === 'level' ? level().examples || [] : composing.presets.slice(0, 4).map(p => p.title);
  C.title.placeholder = list[0] ?? ''; // the example belongs to the Map you write to
  C.chips.replaceChildren(...list.map(t => { const c = h('button', { className: 'chip', type: 'button' }, t); c.addEventListener('click', () => { C.title.value = t; readout(); C.title.focus(); }); return c; }));
}
function readout() {
  const t = C.title.value.trim(), w = composing;
  camDirty = true;
  if (!t) return C.read.replaceChildren(h('span', { className: 'none' }, 'Type an issue title. The Map lights up the terms it knows.'));
  const b = briefOf(t, w.f.onto), rows = [h('span', {}, h('b', {}, 'MAP'), b.length ? b.map(idLabel).join(', ') : h('span', { className: 'none' }, 'nothing matches'))];
  if (vis(w, 'route')) {
    const r = keywordLane(t), why = r.question ? 'the title is a question' : r.money.length || r.access.length ? `it says ${andList([...r.money, ...r.access])}` : 'no money or access words';
    rows.push(h('span', {}, h('b', {}, 'LANE'), `${r.lane}: ${why}`));
  }
  C.read.replaceChildren(...rows);
}
C.title.addEventListener('input', readout);
C.title.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); closeCompose(); } });
C.works.addEventListener('change', () => {
  const w = WORKS.find(x => x.key === C.works.value), k = freeLot(w);
  if (k < 0) { C.works.value = composing.key; return tell(BUSY); }
  composing = here = w; pickLot = k; chips(); readout(); fit();
});
$('c-close').addEventListener('click', closeCompose);
C.form.addEventListener('submit', e => {
  e.preventDefault();
  const t = C.title.value.trim(), w = composing;
  if (!t || !w) return;
  const k = vacant(w.lots[pickLot]) ? pickLot : freeLot(w); // another issue may have taken the lot while you wrote
  if (k < 0) { closeCompose(); return tell(BUSY); }
  seat(w, w.f.file(t, ''), k);
  C.title.value = ''; closeCompose();
});

// The waiting button and W: visit each item that waits for you, in turn.
let waitIx = 0;
function nextWait() {
  const ws = WORKS.flatMap(w => w.hidden ? [] : w.f.items.filter(i => i.state === 'wait').map(it => [w, it]));
  if (!ws.length) return tell('Nothing waits for you.');
  const [w, it] = ws[waitIx++ % ws.length];
  focusOn(w, it.lot); openItem(w, it);
}
function fitView() { if (mode === 'free') whole = !whole; fit(); }
$('b-fit').addEventListener('click', fitView);
$('b-levels').addEventListener('click', () => { if ($('levels').hidden) { levelsList(); openPanel('levels'); } else closePanel('levels'); });

// ── Title screen, levels and the free shift, with an iris between them.
function iris(dir, then) {
  const el = $('iris');
  if (reduce.matches) { el.className = 'iris'; return then?.(); }
  let done = false; const once = () => { if (!done) { done = true; then?.(); } };
  el.className = `iris ${dir}`;
  el.addEventListener('animationend', once, { once: true }); el.addEventListener('animationcancel', once, { once: true });
}
let switching = false, leftFrom = null; // the landing control that left the title, so focus returns to it
function start(next, n = 0) {
  if (switching) return;
  switching = true;
  if (mode === 'title') leftFrom = document.activeElement;
  iris('out', () => {
    switching = false;
    mode = next; lv = n; won = false; whole = false; composing = null; ptrs.clear(); drag = pinch = null;
    C.form.hidden = true; document.body.classList.remove('composing');
    ['info', 'levels'].forEach(closePanel); document.querySelectorAll('dialog[open]').forEach(d => d.close());
    document.body.classList.toggle('landing', mode === 'title'); $('hero').hidden = mode !== 'title'; $('hud').hidden = mode === 'title';
    document.querySelectorAll('#hero .rise').forEach(el => el.classList.remove('rise'));
    said = ''; actKey = null; // null, so a level that starts with no buttons still clears the last level's
    fold(false); setup(); heading(); portrait(false); showActs();
    fit(true); iris('in');
    (mode === 'title' ? (leftFrom?.closest('#hero') ? leftFrom : $('hero')) : $('g-acts').querySelector('button') || $('b-levels')).focus({ preventScroll: true });
  });
}
function setup() {
  if (mode === 'title') { newFactories({}, { auto: true, approver: true }); return warm(); }
  if (mode === 'free') {
    newFactories(); here = WORKS[0];
    WORKS[0].f.file(PRESETS[1].title, PRESETS[1].body);
    schedule = [[2, 1, 1], [4, 0, 2], [8, 1, 0], [11, 0, 8]].map(([at, wi, pi]) => [clock + at, () => { const w = WORKS[wi], p = w.presets[pi]; if (freeLot(w) >= 0) w.f.file(p.title, p.body); }]);
    return tell('Both mills run every stage. Pick a lot to write an issue, and answer what waits for you.');
  }
  const L = level();
  newFactories({ [L.works]: L.stopAt });
  for (const w of WORKS) { if (w.key === L.works) w.show = new Set(L.show); else w.hidden = L.works === 'larkspur'; }
  here = levelWorks(); tell(L.intro);
  const f = here.f, p = PRESETS[0];
  if (L.id === 'card') schedule = [[clock + 1.8, () => f.file(p.title, p.body, { fate: { verify: 1, ci: true, smoke: true } })]];
  if (L.id === 'ship') { // the discount change from level 3 starts this level with verify passed, carrying the answer you gave there
    const it = f.file(p.title, p.body, { fate: { verify: 0, ci: true, smoke: true } });
    for (let i = 0; i < 400 && !it.receipt.length; i++) { f.tick(.25); if (it.why === 'cards') f.answer(it.id, it.cards[0].id, d1 ?? it.cards[0].rec); }
    here.seen = f.log.length;
  }
}
// The title runs both works for a while before anyone looks, so some workshops stand and others go up from the first frame.
function warm() {
  for (let r = 0; r < 5; r++) {
    WORKS.forEach((w, k) => { const p = w.presets[(r * 3 + 1 + k) % w.presets.length]; w.f.file(p.title, p.body); });
    for (let i = 0; i < 36; i++) WORKS.forEach(w => w.f.tick(.25));
  }
  WORKS.forEach(w => { w.seen = w.f.log.length; });
}
$('b-film').addEventListener('click', () => { $('film').showModal(); $('film').querySelector('video').play().catch(() => {}); });
$('film').addEventListener('close', () => $('film').querySelector('video').pause());
$('go-levels').addEventListener('click', () => start('level', 0));
$('go-free').addEventListener('click', () => start('free'));
$('b-home').addEventListener('click', () => start('title'));

// ── The landing page. The lane picker runs the keyword rule, ontofactory's `rule` backend, on a title you type or pick,
// and the film's signpost, a hand over its eyes, holds out the one arm for that lane.
const ARMS = { test: [1, 0, 0], proof: [0, 1, 0], human: [0, 0, 1] };
function pickLane() {
  const t = $('l-title').value.trim(), r = keywordLane(t), lane = t && r.lane;
  $('l-lane').textContent = lane ? `${lane[0].toUpperCase()}${lane.slice(1)} lane` : 'No lane yet';
  $('l-why').textContent = !t ? 'Type an issue title.' : r.question ? 'The title is a question, so a person decides first.'
    : r.money.length || r.access.length ? `It says ${andList([...r.money, ...r.access])}.` : 'No money or access words, and no question.';
  for (const d of $('l-who').children) d.hidden = d.dataset.lane !== lane;
  still($('l-sign'), 7, c => signpost({ x: c.width / 2, y: c.height - 24, k: .86, ext: ARMS[lane] || [0, 0, 0], cover: 1 }));
}
$('l-title').addEventListener('input', pickLane);
document.querySelectorAll('#lanes .chip').forEach(b => b.addEventListener('click', () => { $('l-title').value = b.textContent; pickLane(); }));
// The line's tabs grey out the stages a lane skips: decide in the test lane, and everything after route in the human lane.
const SKIPS = { test: ['decide'], proof: [], human: STAGES.slice(2) };
document.querySelectorAll('#line [data-lane]').forEach(b => b.addEventListener('click', () => {
  for (const x of document.querySelectorAll('#line [data-lane]')) x.setAttribute('aria-pressed', String(x === b));
  for (const s of document.querySelectorAll('#line [data-stage]')) s.classList.toggle('skip', SKIPS[b.dataset.lane].includes(s.dataset.stage));
  $('line-note').textContent = b.dataset.note;
}));
document.querySelectorAll('#hero [data-level]').forEach(b => b.addEventListener('click', () => start('level', +b.dataset.level)));
// The three cards' pictures: the issue with its GO tag, the Map, and a tin bot that checks.
function pictures() {
  still($('p-note'), 6, c => note({ x: c.width / 2 + 16, y: c.height - 14, k: 1.25, tag: 'GO', tagSwing: 0, eyes: {}, mouth: { type: 'smile' } }));
  still($('p-map'), 6, c => mapChar({ x: c.width / 2, y: c.height - 8, k: .86, open: 0, t: 0, eyes: { type: 'open' }, mouth: { type: 'smile' } }));
  still($('p-bot'), 6, c => bot({ x: c.width / 2, y: c.height - 12, k: 1.05, label: 'CHECK', t: 0 }));
}
// Below the first screen the page covers the town, so the title stops drawing it there.
let townSeen = true;
new IntersectionObserver(([e]) => { townSeen = e.isIntersecting; }).observe(document.querySelector('#hero .top'));

// ── The loop: the mills run in real time; drawings change on twos.
let last = performance.now(), uiAt = 0;
function frame(now) {
  if (mode === 'title' && !townSeen) { last = now; return requestAnimationFrame(frame); }
  const dt = Math.min(.1, (now - last) / 1000); last = now;
  for (const w of WORKS) w.f.tick(dt);
  clock += dt;
  if (mode === 'title') {
    spawnIn -= dt;
    if (spawnIn <= 0) {
      const w = WORKS[Math.random() < .6 ? 0 : 1], p = w.presets[Math.floor(Math.random() * w.presets.length)];
      if (w.f.items.filter(i => !OUT.has(i.state)).length < 3) w.f.file(p.title, p.body);
      spawnIn = 2.5 + Math.random() * 2.5;
    }
    if (!reduce.matches) landingCam(clock);
  }
  while (schedule.length && clock >= schedule[0][0]) schedule.shift()[1]();
  for (const w of WORKS) for (; w.seen < w.f.log.length; w.seen++) { onEvent(w, w.f.log[w.seen]); camDirty = true; }
  if (mode === 'level' && !won && level().won(levelWorks().f)) levelDone();
  if (camTo) {
    cam.x = lerp(cam.x, camTo.x, .16); cam.y = lerp(cam.y, camTo.y, .16); cam.z = lerp(cam.z, camTo.z, .16); keepIn();
    if (Math.abs(cam.x - camTo.x) < .5 && Math.abs(cam.y - camTo.y) < .5 && Math.abs(cam.z - camTo.z) < .002) camTo = null;
  }
  if (mode !== 'title' && now - uiAt > 200) { uiAt = now; showActs(); }
  const twos = Math.floor(clock * 12);
  if (twos !== lastFrame || camDirty) { lastFrame = twos; camDirty = false; draw(reduce.matches ? 0 : twos / 12); }
  requestAnimationFrame(frame);
}

resize();
$('hero').focus({ preventScroll: true }); // so Space and the arrow keys scroll the landing page
// A missing font must not stop the complex: wait for the fonts at most 2.5 s, and carry on if one fails.
await Promise.race([Promise.allSettled(['17px Limelight', '20px Shrikhand'].map(s => document.fonts.load(s))), new Promise(r => setTimeout(r, 2500))]);
if (!WORKS[0].f) { newFactories({}, { auto: true, approver: true }); warm(); fit(true); } // a mode chosen while the fonts loaded keeps its factories
pickLane(); pictures(); // the signpost's arms and the bot's label are set in Limelight
document.fonts.ready.then(() => { pickLane(); pictures(); }); // again, for fonts that took longer than 2.5 s
requestAnimationFrame(frame);
