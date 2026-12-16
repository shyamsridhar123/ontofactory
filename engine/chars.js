// chars.js: the cast of "One Map", all original and drawn for this film.
// Ledger (a ledger book in an accountant's visor), Tappy (a desk typewriter), the Map (a folded paper map that opens
// into a chart of the business), the note (the issue, with its GO tag), the tin bots (wind-up agents) and the signpost (the router).
// Local coordinates: origin = the ground between the feet, y grows downwards.
import * as T from './toon.js';
import { clamp, lerp, TAU, hash, ss, back } from './lib.js';
import { P, ribbon, union, fillLocal, roundPoly, hull, pieEye, brow, mouth, glove, shoe, hose } from './parts.js';
export { P };
const { shape, stroke, ell, arc, spline, quad, rr, rect, push, pop, translate, rotate, scale, transform, tx, S } = T;
const D2R = Math.PI / 180;

// ──────────────────── rig helpers ────────────────────
function begin(p) { push(); translate(p.x || 0, p.y || 0); if (p.mirror) scale(-1, 1); scale(p.k || 1); scale(p.sx || 1, p.sy || 1); if (p.lean) rotate(p.lean); }
function legs(p, hipY, hipDX, footDX, w, shoeK) {
  for (const [key, s] of [['legL', -1], ['legR', 1]]) { const L = p[key] || { x: s * footDX, y: 0 }; hose([s * hipDX, hipY], [L.x, L.y - 7 * shoeK], L.bend ?? s * 3, w); }
  for (const [key, s] of [['legL', -1], ['legR', 1]]) { const L = p[key] || { x: s * footDX, y: 0 }; shoe(L.x - 6 * shoeK * (L.dir ?? s), L.y, L.dir ?? s, shoeK, L.ang || 0); }
}
// arms: A = { x, y, hand, rot, bend, front, via:[pts] (a long stretched hose), hk, flip, hold(x,y,ang) }
function arms(p, front, shL, shR, w, hk) {
  for (const [key, s, sh] of [['armL', -1, shL], ['armR', 1, shR]]) {
    const A = p[key]; if (!A || !!A.front !== front) continue;
    let ang;
    if (A.via) { const c = spline([sh, ...A.via, [A.x, A.y]], false, 10); shape(ribbon(c, w, w), { fill: P.ink, lw: S.lw * .8 }); const q = c[c.length - 3]; ang = A.rot ?? Math.atan2(A.y - q[1], A.x - q[0]); }
    else { hose(sh, [A.x, A.y], A.bend ?? s * -12, w); ang = A.rot ?? Math.atan2(A.y - sh[1], A.x - sh[0]); }
    if (A.hold) A.hold(A.x, A.y, ang);
    if (A.hand !== 'none') glove(A.x, A.y, ang, A.hand || 'open', A.hk ?? hk, { flip: A.flip ?? s < 0 });
  }
}

// A box seen slightly from above. X across, Y up (0..h), Z towards the viewer; turn (degrees, + = faces right) about the vertical axis.
export function box3(w, h, d, { e = .22, turn = 0, lift = 0 } = {}) {
  const th = turn * D2R, ce = Math.cos(e), se = Math.sin(e), ct = Math.cos(th), st = Math.sin(th), hw = w / 2, hd = d / 2;
  const pr = (X, Y, Z) => { const x2 = X * ct + Z * st, z2 = -X * st + Z * ct; return [x2, -Y * ce + z2 * se - lift]; };
  const F = [
    { n: 'front', N: [st, 0, ct], q: [[-hw, h, hd], [hw, h, hd], [hw, 0, hd], [-hw, 0, hd]] },
    { n: 'right', N: [ct, 0, -st], q: [[hw, h, hd], [hw, h, -hd], [hw, 0, -hd], [hw, 0, hd]] },
    { n: 'back', N: [-st, 0, -ct], q: [[hw, h, -hd], [-hw, h, -hd], [-hw, 0, -hd], [hw, 0, -hd]] },
    { n: 'left', N: [-ct, 0, st], q: [[-hw, h, -hd], [-hw, h, hd], [-hw, 0, hd], [-hw, 0, -hd]] },
    { n: 'top', N: [0, 1, 0], q: [[-hw, h, -hd], [hw, h, -hd], [hw, h, hd], [-hw, h, hd]] },
  ];
  F.forEach(f => { f.c = f.q.map(q => pr(q[0], q[1], q[2])); });
  const vis = F.filter(f => f.n === 'top' || f.N[2] > .02);
  const all = []; for (const X of [-hw, hw]) for (const Y of [0, h]) for (const Z of [-hd, hd]) all.push(pr(X, Y, Z));
  const hl = hull(all), xs = hl.map(q => q[0]), ys = hl.map(q => q[1]);
  const aff = f => { const c = f.c, o = [(c[0][0] + c[2][0]) / 2, (c[0][1] + c[2][1]) / 2], u = [(c[1][0] - c[0][0]) / 2, (c[1][1] - c[0][1]) / 2], v = [(c[3][0] - c[0][0]) / 2, (c[3][1] - c[0][1]) / 2]; return [u[0], u[1], v[0], v[1], o[0], o[1]]; };
  const half = n => [n === 'left' || n === 'right' ? hd : hw, n === 'top' ? hd : h / 2];
  return { pr, F, vis, hl, aff, half, face: n => vis.find(f => f.n === n), minX: Math.min(...xs), maxX: Math.max(...xs), minY: Math.min(...ys), maxY: Math.max(...ys), w, h, d };
}
// Enter a face's own coordinates: x across (−fw..fw), y down (−fh..fh), origin at the face centre
export function onFace(B, f, fn) { push(); transform(...B.aff(f)); const [fw, fh] = B.half(f.n); scale(1 / fw, 1 / fh); fn(fw, fh); pop(); }
// Draw a box body: rounded silhouette, each visible face in its colour, decorations per face, inner edges
export function drawBox(B, cols, deco, o = {}) {
  const sil = roundPoly(B.hl, o.round ?? 8);
  shape(sil, {
    fill: cols.front, lw: o.lw, shade: () => {
      for (const f of B.vis) { fillLocal(f.c, cols[f.n] || cols.front); if (deco) onFace(B, f, (fw, fh) => deco(f.n, fw, fh)); }
    }
  });
  for (let i = 0; i < B.vis.length; i++) for (let j = i + 1; j < B.vis.length; j++) {
    const A = B.vis[i].q, C = B.vis[j].q, sh = A.filter(q => C.some(r => r[0] === q[0] && r[1] === q[1] && r[2] === q[2]));
    if (sh.length === 2) { const [e0, e1] = sh.map(q => B.pr(q[0], q[1], q[2])), k0 = .08; stroke([[lerp(e0[0], e1[0], k0), lerp(e0[1], e1[1], k0)], [lerp(e0[0], e1[0], 1 - k0), lerp(e0[1], e1[1], 1 - k0)]], S.lw * .55, { boil: .6 }); }
  }
}
const face2 = (E, cx, cy, dx, rx, ry, lidCol, o = {}) => { pieEye(cx - dx, cy, rx, ry, { ...E, lidCol, side: 1, lwk: o.lwk }); pieEye(cx + dx, cy, rx, ry, { ...E, lidCol, side: -1, lwk: o.lwk }); };

// ──────────────────── Ledger (the business) ────────────────────
export const LEDGER = { w: 150, h: 196, d: 44, leg: 46 };
// p: x,y,k,sx,sy,lean,turn, armL/armR, legL/legR, eyes, mouth, brows, tail: 'wag'|'curl'|'droop'|'q', t, blush
export function ledger(p) {
  const { w, h, d, leg } = LEDGER, t = p.t || 0;
  begin(p);
  const B = box3(w, h, d, { e: .2, turn: p.turn ?? 16, lift: leg });
  // ribbon bookmark: a tail out of the bottom of the page block, behind the body
  const tail = p.tail || 'wag', base = B.pr(w * .36, 6, -d * .2), wg = Math.sin(t * 9) * (tail === 'wag' ? 1 : 0);
  const tc = tail === 'droop' ? [base, [base[0] + 26, base[1] + 6], [base[0] + 44, base[1] + 2]]
    : tail === 'curl' ? [base, [base[0] + 34, base[1] - 8], [base[0] + 50, base[1] - 40], [base[0] + 32, base[1] - 60], [base[0] + 18, base[1] - 44]]
      : [base, [base[0] + 30, base[1] - 4 + wg * 6], [base[0] + 56, base[1] - 24 + wg * 14], [base[0] + 66, base[1] - 50 + wg * 10]];
  shape(ribbon(spline(tc, false, 6), 15, 11), { fill: P.dark, lw: S.lw * .8 });
  legs(p, -leg + 6, 28, 34, 12, .92);
  const shY = -leg - h * .52;
  arms(p, false, [B.minX + 10, shY], [B.maxX - 10, shY], 12, .86);
  drawBox(B, { front: P.white, left: P.dark, right: P.pale, top: P.pale, back: P.white }, (n, fw, fh) => {
    if (n === 'front') {
      fillLocal([[fw * .7, -fh], [fw, -fh], [fw, fh], [fw * .7, fh]], P.light);              // form shadow (away from the upper-left light)
      for (const [sx, sy] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) fillLocal([[sx * fw, sy * fh], [sx * (fw - 40), sy * fh], [sx * fw, sy * (fh - 40)]], P.dark);   // leather corners
      stroke([[-fw * .82, fh * .62], [fw * .62, fh * .62]], S.lw * .5, { line: P.mid });
      stroke([[-fw * .82, fh * .74], [fw * .62, fh * .74]], S.lw * .5, { line: P.mid });
    }
    if (n === 'left') for (const yy of [-.74, -.42, .42, .74]) fillLocal(rect(-fw, yy * fh - 6, fw * 2, 12), P.ink);   // spine bands
    if (n === 'top') for (let i = -4; i <= 4; i++) stroke([[-fw * .9, i * fh * .19], [fw * .86, i * fh * .19]], S.lw * .28, { line: P.mid, boil: .3 });
    if (n === 'right') for (let i = -4; i <= 4; i++) stroke([[i * fw * .19, -fh * .92], [i * fw * .19, fh * .92]], S.lw * .28, { line: P.mid, boil: .3 });   // page edges
  });
  // face on the cover
  const fr = B.face('front');
  if (fr) onFace(B, fr, (fw, fh) => {
    const E = p.eyes || {};
    face2(E, -4, -fh * .2, 25, 19, 27, P.white);
    if (p.brows) { brow(-29, -fh * .2 - 38, 26, p.brows, -1); brow(21, -fh * .2 - 38, 26, p.brows, 1); }
    const M = p.mouth || { type: 'smile' };
    mouth(-4, fh * .22, M.w || 54, M.type, M);
    if (p.blush) { shape(ell(-46, fh * .14, 10, 6), { fill: P.light, stroke: false, boil: .3 }); shape(ell(38, fh * .14, 10, 6), { fill: P.light, stroke: false, boil: .3 }); }
    // the accountant's visor: a translucent brim over the brow, with its band
    const vy = -fh * .2 - 38;
    fillLocal(rect(-fw, vy - 12, fw * 2, 7), P.dark);   // the band round the cover
    shape([[-fw * .78, vy - 6], [fw * .78, vy - 6], [fw * .98, vy + 14], [-fw * .98, vy + 14]], { fill: 'rgba(110,108,102,.5)', lw: S.lw * .7 });
  });
  arms(p, true, [B.minX + 10, shY], [B.maxX - 10, shY], 12, .86);
  pop();
}

// ──────────────────── Tappy (tech): a desk typewriter ────────────────────
// p: x,y,k,sx,sy,lean,turn(−30..30, faces left when negative), armL/armR, legL/legR, eyes, mouth, brows,
//    sheet: { h (height above the roller), curl (−1..1), lines (0..1 typed), text: fn(x,y,w,h) }, bell (0..1 ring), keys: fn(i) → key press 0..1, t
export function tappy(p) {
  const t = p.t || 0, turn = clamp(p.turn ?? -12, -30, 30), fx = turn * 1.1;
  begin(p);
  legs(p, -44, 46, 54, 13, .96);
  arms(p, false, [-120, -126], [120, -126], 13, .9);
  // carriage-return lever (behind, at the left end of the roller)
  shape(ribbon(spline([[-136, -214], [-162, -236], [-170, -258], [-156, -270]], false, 6), 9, 8), { fill: P.light, lw: S.lw * .7 });
  // the sheet of paper, rising from the roller
  const SH = p.sheet || { h: 70 }, shH = SH.h ?? 70, cu = SH.curl || 0, sw = SH.w ?? 116;
  if (shH > 2) {
    const top = -218 - shH;
    const pts = [[-sw / 2, -214], [-sw / 2, top + 10], ...quad([-sw / 2, top + 10], [-sw / 4, top - 6 + cu * 12], [0, top + cu * 18], 6).slice(1), ...quad([0, top + cu * 18], [sw / 4, top + 20 + cu * 22], [sw / 2, top + 4 + cu * 30], 6).slice(1), [sw / 2, -214]];
    shape(pts, { fill: P.white, shade: () => { fillLocal([[sw * .3, -214], [sw / 2, -214], [sw / 2, top - 10], [sw * .3, top - 10]], P.pale); if (SH.text) SH.text(-sw / 2, top, sw, shH); else { const n = Math.floor((SH.lines ?? 0) * 6); for (let i = 0; i < n; i++) stroke([[-sw * .36, top + 22 + i * 11], [sw * (.36 - (i % 3) * .08), top + 22 + i * 11]], S.lw * .45, { line: P.dmid }); } } });
  }
  // keyboard deck
  shape(roundPoly([[-132, -42], [132, -42], [114, -124], [-114, -124]], 10), { fill: P.dark, shade: () => fillLocal([[64, -42], [132, -42], [114, -124], [74, -124]], P.ink) });
  let ki = 0;
  for (const [ry, n, kw] of [[-60, 9, 22], [-82, 8, 21], [-104, 7, 20]]) for (let i = 0; i < n; i++, ki++) {
    const press = p.keys ? p.keys(ki) : 0, x = (i - (n - 1) / 2) * (kw + 3);
    shape(ell(x + fx * .15, ry + press * 4, kw * .42, kw * .3 * (1 - press * .3), 14), { fill: P.white, lw: S.lw * .5, boil: .5 });
  }
  // body
  shape(roundPoly([[-116, -122], [116, -122], [104, -204], [-104, -204]], 16), {
    fill: P.dmid, shade: () => { fillLocal([[62, -122], [116, -122], [104, -204], [56, -204]], P.dark); fillLocal([[-104, -204], [-70, -204], [-84, -122], [-116, -122]], P.mid); }
  });
  // face plate
  shape(rr(-80 + fx, -198, 160, 72, 24), { fill: P.light, lw: S.lw * .8, shade: () => fillLocal(rect(40 + fx, -200, 50, 80), P.mid) });
  const E = p.eyes || {};
  face2(E, fx - 2, -170, 24, 18, 23, P.light, { lwk: .8 });
  if (p.brows) { brow(fx - 26, -204, 24, p.brows, -1); brow(fx + 22, -204, 24, p.brows, 1); }
  const M = p.mouth || { type: 'smile' };
  mouth(fx, -142, M.w || 46, M.type, M);
  // ribbon spools on the top deck
  for (const s of [-1, 1]) shape(ell(s * 64, -208, 24, 7, 18), { fill: P.light, lw: S.lw * .7 });
  // roller (platen) with knobs
  shape(rr(-140, -224, 280, 22, 11), { fill: P.ink, lw: S.lw * .8, shade: () => stroke([[-128, -218], [128, -218]], S.lw * .35, { line: P.mid, boil: .3 }) });
  for (const s of [-1, 1]) shape(ell(s * 146, -213, 13, 17, 18), { fill: P.white, lw: S.lw * .7 });
  // bell (rings)
  const rg = p.bell || 0, bj = rg ? Math.sin(t * 90) * 4 * rg : 0;
  shape(arc(98 + bj, -202, 14, 12, Math.PI, TAU, 12), { fill: P.white, lw: S.lw * .7 });
  if (rg > .2) for (const a of [-.9, -.5, -.1]) stroke([[98 + Math.cos(a - 1.5) * 24, -210 + Math.sin(a - 1.5) * 24], [98 + Math.cos(a - 1.5) * 34, -210 + Math.sin(a - 1.5) * 34]], S.lw * .7);
  arms(p, true, [-120, -126], [120, -126], 13, .9);
  pop();
}

// ──────────────────── the Map (the ontology) ────────────────────
// p: x,y,k,sx,sy,lean, open (0 folded … 1 side panels open … 2 top panel open), armL/armR (when folded), eyes, mouth, t,
//    chart(W, H, x0, y0): draws the chart content in sheet coordinates (only when open ≥ 2), holdOpen (arms hold the sheet's sides)
export const MAPF = { w: 118, h: 150, leg: 40 };
export function mapChar(p) {
  const { w, h, leg } = MAPF, o = p.open || 0, o1 = clamp(o, 0, 1), o2 = clamp(o - 1, 0, 1);
  begin(p);
  const W = lerp(w, w * 3.4, back(o1, 1.4)), Hh = lerp(h, h * 2.2, back(o2, 1.4));
  const x0 = -W / 2, y1 = -leg, y0 = y1 - Hh;
  legs(p, y1 + 4, 22, 30, 11, .8);
  const shY = y1 - Math.min(Hh * .55, 90);
  const shL = [x0 + 6, shY], shR = [-x0 - 6, shY];
  if (o < .05) arms(p, false, shL, shR, 11, .78);
  // panels: seams where the sheet folds; the panels that are still opening are skewed a little
  const sheet = [[x0, y0], [-x0, y0], [-x0, y1], [x0, y1]];
  shape(sheet, {
    fill: P.paper, shade: () => {
      // old-map border: a double rule
      stroke(rect(x0 + 10, y0 + 10, W - 20, Hh - 20), S.lw * .5, { line: P.dmid, closed: true });
      stroke(rect(x0 + 16, y0 + 16, W - 32, Hh - 32), S.lw * .25, { line: P.dmid, closed: true });
      // fold seams
      if (o > .02) for (const sx of [-1, 1]) stroke([[sx * w / 2 * (W / (w * 3.4)) * 3.4 / 3, y0 + 4], [sx * w / 2 * (W / (w * 3.4)) * 3.4 / 3, y1 - 4]], S.lw * .3, { line: P.light });
      if (o > 1.02) stroke([[x0 + 4, y0 + Hh * .46], [-x0 - 4, y0 + Hh * .46]], S.lw * .3, { line: P.light });
      // the panels still in motion carry a shadow
      if (o > 0 && o < 1) for (const sx of [-1, 1]) fillLocal([[sx * w / 2, y0], [sx * W / 2, y0], [sx * W / 2, y1], [sx * w / 2, y1]], `rgba(60,58,54,${.35 * (1 - o1)})`);
      if (o > 1 && o < 2) fillLocal([[x0, y0], [-x0, y0], [-x0, y1 - h], [x0, y1 - h]], `rgba(60,58,54,${.35 * (1 - o2)})`);
      // folded: a compass rose printed on the cover
      if (o < .5) compass(w * .24, y1 - h * .22, 20, 1 - o * 2);
      if (o >= 2 && p.chart) p.chart(W, Hh, x0, y0);
    }
  });
  // the face: on the cover when folded; in a cartouche at the top of the open sheet
  const E = p.eyes || {}, M = p.mouth || { type: 'smile' };
  const fk = lerp(1, .78, o2), fcx = 0, fcy = lerp(y1 - h * .62, y0 + 58, o2);
  if (o2 > .3) shape(ell(fcx, fcy + 6, 96 * fk, 62 * fk), { fill: P.white, lw: S.lw * .8 });
  push(); translate(fcx, fcy); scale(fk);
  face2(E, 0, -6, 21, 16, 22, P.paper);
  mouth(0, 30, M.w || 44, M.type, M);
  pop();
  if (o >= .05) {
    // the arms hold the sheet by its sides
    const hy = y0 + Hh * .5;
    for (const s of [-1, 1]) glove(s * (W / 2 + 4), hy, s > 0 ? Math.PI : 0, 'grab', .78, { flip: s > 0 });
  }
  if (o < .05) arms(p, true, shL, shR, 11, .78);
  pop();
}
export function compass(cx, cy, r, a = 1) {
  if (a <= 0) return;
  const pts = []; for (let i = 0; i < 8; i++) { const ang = i / 8 * TAU - Math.PI / 2, rr2 = i % 2 ? r * .38 : r; pts.push([cx + Math.cos(ang) * rr2, cy + Math.sin(ang) * rr2]); }
  shape(pts, { fill: P.light, lw: S.lw * .5, alpha: a });
  shape(ell(cx, cy, r * .2, r * .2, 10), { fill: P.ink, stroke: false, alpha: a });
}

// ──────────────────── the note (the issue) ────────────────────
// p: x,y,k,..., armL/armR, legL/legR, eyes, mouth, tag ('GO' or null), tagSwing, lines (fn drawing text on the paper), t
export const NOTE = { w: 74, h: 92, leg: 22 };
export function note(p) {
  const { w, h, leg } = NOTE, t = p.t || 0;
  begin(p);
  const x0 = -w / 2, y1 = -leg, y0 = y1 - h;
  legs(p, y1 + 2, 14, 18, 8, .52);
  arms(p, false, [x0 + 4, y1 - h * .45], [-x0 - 4, y1 - h * .45], 8, .5);
  // GO tag on a string from the top-left corner
  if (p.tag) {
    const sw = (p.tagSwing ?? Math.sin(t * 6)) * .35, ax = x0 + 6, ay = y0 + 6, tl = 34;
    const tx_ = ax - 22 + Math.sin(sw) * 8, ty_ = ay - tl * Math.cos(sw) * .4 + 10;
    stroke(quad([ax, ay], [ax - 12, ay - 16], [tx_ + 10, ty_ - 10]), S.lw * .4);
    push(); translate(tx_, ty_); rotate(-.5 + sw);
    shape([[-20, -12], [12, -12], [22, 0], [12, 12], [-20, 12]], { fill: P.white, lw: S.lw * .6 });
    shape(ell(13, 0, 3, 3, 8), { fill: P.ink, stroke: false });
    T.text(p.tag, -4, 1, { font: '15px Limelight', fill: P.ink });
    pop();
  }
  shape([[x0, y0], [-x0 - 16, y0], [-x0, y0 + 16], [-x0, y1], [x0, y1]], {
    fill: P.white, shade: () => { fillLocal([[w * .28, y0], [-x0, y0], [-x0, y1], [w * .28, y1]], P.pale); if (p.lines) p.lines(x0, y0, w, h); }
  });
  shape([[-x0 - 16, y0], [-x0 - 16, y0 + 16], [-x0, y0 + 16]], { fill: P.light, lw: S.lw * .6 });
  const E = p.eyes || {}, M = p.mouth || { type: 'smile' }, fy = p.faceY ?? .36, ek = p.eyeK ?? 1;
  face2(E, -2, y0 + h * fy, 12 * ek, 9.5 * ek, 13 * ek, P.white, { lwk: .7 });
  mouth(-2, y0 + h * (p.mouthY ?? fy + .3), (M.w || 24) * ek, M.type, M);
  arms(p, true, [x0 + 4, y1 - h * .45], [-x0 - 4, y1 - h * .45], 8, .5);
  pop();
}

// ──────────────────── the tin bots (the agents) ────────────────────
// p: x,y,k,...,turn, label ('PLAN'|'BUILD'|'CHECK'), q (0..1 the antenna curls into a question mark), key (wind-up key angle),
//    armL/armR, legL/legR, eyes, mouth, brows, t, badge (extra text under the label)
export const BOT = { w: 80, h: 90, d: 58, leg: 30 };
export function bot(p) {
  const { w, h, d, leg } = BOT, t = p.t || 0;
  begin(p);
  const B = box3(w, h, d, { e: .26, turn: p.turn ?? 0, lift: leg });
  // wind-up key: out of the back, seen at the side
  const kb = B.pr(0, h * .52, -d / 2), ka = p.key ?? t * 6, kside = (p.turn ?? 0) >= 0 ? -1 : 1;
  push(); translate(kb[0] + kside * (w * .5 + 6), kb[1]);
  stroke([[0, 0], [kside * -14, 0]], S.lw * 1.3);
  const kw = Math.abs(Math.cos(ka)) * 16 + 4;
  shape(ell(0, -12, kw * .7, 11, 12), { fill: P.light, lw: S.lw * .6 }); shape(ell(0, 12, kw * .7, 11, 12), { fill: P.light, lw: S.lw * .6 });
  pop();
  legs(p, -leg + 4, 18, 22, 9, .62);
  const shY = -leg - h * .48;
  arms(p, false, [B.minX + 7, shY], [B.maxX - 7, shY], 9, .62);
  drawBox(B, { front: P.pale, left: P.white, right: P.light, top: P.white }, (n, fw, fh) => {
    if (n === 'front') {
      fillLocal([[fw * .66, -fh], [fw, -fh], [fw, fh], [fw * .66, fh]], P.light);
      for (const [rx, ry] of [[-.86, -.86], [.86, -.86], [-.86, .86], [.86, .86]]) shape(ell(rx * fw, ry * fh, 3, 3, 8), { fill: P.dmid, stroke: false, boil: 0 });
      if (p.label) { shape(rr(-fw * .82, fh * .16, fw * 1.64, fh * .58, 5), { fill: P.white, lw: S.lw * .55 }); T.text(p.label, 0, fh * .46, { font: `${Math.round(fh * .29)}px Limelight`, fill: P.ink }); }
    }
    if (n === 'top') stroke([[-fw * .5, 0], [fw * .5, 0]], S.lw * .4, { line: P.mid });
  });
  const fr = B.face('front');
  if (fr) onFace(B, fr, (fw, fh) => {
    const E = p.eyes || {};
    face2(E, 0, -fh * .42, 15, 11.5, 15, P.pale, { lwk: .75 });
    if (p.brows) { brow(-15, -fh * .42 - 22, 16, p.brows, -1); brow(15, -fh * .42 - 22, 16, p.brows, 1); }
    const M = p.mouth || { type: 'smile' };
    mouth(0, -fh * .02, M.w || 26, M.type, M);
  });
  // antenna: a spring and a ball; with q → 1 the wire curls into a question mark
  const top = B.pr(0, h, 0), q = clamp(p.q || 0, 0, 1), bob = Math.sin(t * 8) * 3;
  const springPts = []; for (let i = 0; i <= 10; i++) springPts.push([top[0] + (i % 2 ? 6 : -6) * (i > 0 && i < 10 ? 1 : 0), top[1] - i * 4.2]);
  const qPts = [[top[0], top[1]], [top[0], top[1] - 14], [top[0] + 2, top[1] - 26], [top[0] + 20, top[1] - 38], [top[0] + 22, top[1] - 60], [top[0] + 4, top[1] - 74], [top[0] - 16, top[1] - 66]];
  if (q < .5) { const k = 1 - q * 2; const pts = springPts.map(([x, y], i) => [lerp(top[0], x, k), lerp(top[1] - i * 3.4, y, 1)]); stroke(pts, S.lw * .8); shape(ell(pts[pts.length - 1][0], pts[pts.length - 1][1] - 6 + bob * k, 8, 8, 12), { fill: P.white, lw: S.lw * .7 }); }
  else { const k = (q - .5) * 2, c = spline(qPts, false, 6), n = Math.max(2, Math.round(c.length * k)); stroke(c.slice(0, n), S.lw * 1.1); shape(ell(top[0], top[1] + 0, 7, 7, 12), { fill: P.white, lw: S.lw * .6 }); if (k > .95) shape(ell(top[0] + 1, top[1] + 18, 6, 6, 10), { fill: P.ink, stroke: false }); }
  arms(p, true, [B.minX + 7, shY], [B.maxX - 7, shY], 9, .62);
  pop();
}

// ──────────────────── the signpost (the router) ────────────────────
// p: x,y,k,..., ext:[a,b,c] (0..1 each arm board springs out), labels:['TEST','PROOF','HUMAN'], glasses (0..1), cover (0..1 a hand over the eyes),
//    eyes, mouth, brows, t, lean
export function signpost(p) {
  const t = p.t || 0;
  begin(p);
  // mound
  shape(arc(0, 0, 70, 22, Math.PI, TAU, 16).concat([[70, 4], [-70, 4]]), { fill: P.dmid, lw: S.lw * .7 });
  // post
  shape(rr(-24, -350, 48, 352, 10), {
    fill: P.pale, shade: () => { fillLocal(rect(8, -360, 20, 370), P.light); for (const [y, l] of [[-300, 30], [-210, 22], [-120, 34], [-60, 18]]) stroke(quad([-14, y], [-6, y - 6], [-14 + l * .5, y - 2]), S.lw * .35, { line: P.mid }); }
  });
  // arm boards: arrows that end in a pointing glove
  const ext = p.ext || [0, 0, 0], labels = p.labels || ['TEST', 'PROOF', 'HUMAN'];
  const BO = [{ y: -250, dir: -1, ang: -.12 }, { y: -196, dir: 1, ang: .1 }, { y: -142, dir: -1, ang: .14 }];
  BO.forEach((b, i) => {
    const e = clamp(ext[i], 0, 1.2); if (e <= .01) return;
    push(); translate(0, b.y); rotate(b.ang * b.dir); scale(b.dir * e, 1);
    const L = 190;
    shape([[10, -22], [L, -22], [L + 16, 0], [L, 22], [10, 22]], { fill: P.white, lw: S.lw * .8, shade: () => fillLocal(rect(10, 10, L + 20, 14), P.pale) });
    push(); if (b.dir < 0) scale(-1, 1); T.text(labels[i], (b.dir < 0 ? -1 : 1) * (L * .5 + 6), 2, { font: '30px Limelight', fill: P.ink }); pop();
    glove(L + 14, 0, 0, 'point', .8);
    pop();
  });
  // face
  const E = p.eyes || {}, M = p.mouth || { type: 'smile' };
  face2(E, 0, -312, 13, 10, 14, P.pale, { lwk: .75 });
  if (p.brows) { brow(-13, -334, 14, p.brows, -1); brow(13, -334, 14, p.brows, 1); }
  mouth(0, -283, M.w || 24, M.type, M);
  if ((p.glasses || 0) > .02) {
    const gy = lerp(-370, -312, ss(p.glasses));
    for (const s of [-1, 1]) shape(ell(s * 14, gy, 15, 15, 16), { fill: 'rgba(250,248,240,.18)', lw: S.lw * .7 });
    stroke([[-1, gy], [1, gy]], S.lw * .7); stroke([[-29, gy - 2], [-36, gy - 6]], S.lw * .6); stroke([[29, gy - 2], [36, gy - 6]], S.lw * .6);
  }
  // a hand over the eyes ("never the code")
  if ((p.cover || 0) > .02) { const c = ss(p.cover); hose([-22, -230], [lerp(-80, -6, c), lerp(-200, -318, c)], -30, 10); glove(lerp(-80, -6, c), lerp(-200, -318, c), lerp(-1, -.1, c), 'open', .74); }
  pop();
}
