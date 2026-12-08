// Compiled beside bend.ts at the pinned upstream revision. This inspects the
// parsed book; only the separate upstream --verdict invocation checks proofs.
import * as fs from "node:fs";
import * as path from "node:path";
import * as B from "./bend.ts";

type Input = {laws: string, proof: string, subject: string, entrypoint: string,
  required: string[], allowed: string[], lawHelpers: string[], production?: string[]};
const root = "/work";
const abs = (file: string) => path.join(root, file);
const key = (file: string, name: string) => file.slice(0, -5) + ":" + name;

function requireThat(value: unknown, why: string): asserts value {
  if (!value) throw new Error(why);
}

async function load(file: string, allow: Set<string>) {
  const book = B.book_nil(), seen = new Map<string, string | null>();
  const ns = file === "CHECK.bend" ? "" : file.slice(0, -5);
  await B.book_load(book, abs(file), ns, seen, undefined, root);
  for (const real of seen.keys())
    requireThat(real === B.BASE_BEND || allow.has(real), "undeclared proof dependency");
  return {book, seen};
}

// Inspect the result, not a binder's domain or an annotation. Expand only
// approved helpers, with their actual arguments; production names stay opaque.
function mentionsSubject(term: B.HTerm, subject: string, helpers: Map<string, B.HTerm>,
                         active = new Set<string>()): boolean {
  const mentions = (x: B.HTerm) => mentionsSubject(x, subject, helpers, active);
  const t = B.term_strip(term);
  switch (t.$) {
    case "Ref": case "App": {
      const [head, args] = B.term_unapply<B.HBody>(t);
      if (head.$ !== "Ref") return mentions(head) || args.some(mentions);
      if (head.k === subject) return true;
      const body = helpers.get(head.k);
      if (!body) return args.some(mentions);
      const site = `${head.k}:${head.s?.file.ns}:${head.s?.beg}`;
      if (active.has(site)) return false;
      const next = new Set(active).add(site);
      return mentionsSubject(args.reduce((f, x) => B.term_apply(f, x), body), subject, helpers, next);
    }
    case "All": return mentions(t.B(B.Var(t.k, 0)));
    case "Lam": return mentions(t.f(B.Var(t.k, 0)));
    case "Let": return mentions(t.f(t.v));
    case "Eql": case "Min": return mentions(t.a) || mentions(t.b);
    case "ADT": case "Ctr": return t.x.some(mentions);
    case "Mat": return mentions(t.h) || mentions(t.m);
    case "Rwt": return mentions(t.f) || mentions(t.p);
    default: return false;
  }
}

async function inspect(input: Input) {
  const allow = new Set(input.allowed.map(abs));
  // The standalone packaging smoke predates the production list. It has one source.
  const production = input.production === undefined ? [input.subject] : input.production;
  requireThat(production.includes(input.subject) && production.every(p => allow.has(abs(p))),
    "invalid production file list");
  const app = await load(input.subject, new Set(production.map(abs)));
  const subject = key(input.subject, input.entrypoint);
  const target = app.book.tlds[subject];
  requireThat(target?.$ === "Def" && target.v !== null, "entrypoint is not defined in its production closure");
  const approved = [input.laws, ...input.lawHelpers];
  const laws = await load(input.laws, new Set([...app.seen.keys(), ...approved.map(abs)]));
  requireThat(laws.seen.has(abs(input.subject)), "laws did not import the production subject");
  const namespaces = new Set(approved.map(s => s.slice(0,-5)));
  const helpers = new Map<string, B.HTerm>();
  for (const [name, def] of Object.entries(laws.book.tlds))
    if (def.$ === "Def" && def.v !== null && namespaces.has(name.split(":")[0])) helpers.set(name, def.v);
  const declared = Object.entries(laws.book.tlds)
    .filter(([k,t]) => k.startsWith(input.laws.slice(0,-5) + ":") && t.$ === "Def" && t.l)
    .map(([k]) => k.split(":")[1]).sort();
  requireThat(JSON.stringify(declared) === JSON.stringify(input.required), "approved law inventory mismatch");
  for (const law of declared) {
    const d = laws.book.tlds[key(input.laws, law)] as B.Def;
    requireThat(d.v === null && !d.i, "approved law is not an open claim");
    requireThat(mentionsSubject(d.T, subject, helpers), "law result does not refer to the approved subject: " + law);
  }
  const proof = await load(input.proof, allow);
  requireThat(proof.seen.has(abs(input.laws)), "proof did not import approved LAWS.bend");
  for (const law of declared) {
    const def = proof.book.tlds[key(input.laws, law)];
    requireThat(def?.$ === "Def" && def.l && def.v !== null && !def.u && !def.i, "missing proof for " + law);
  }
  allow.add(abs("CHECK.bend"));
  await load("CHECK.bend", allow);
  process.stdout.write(JSON.stringify({version: 1, laws: declared}) + "\n");
}

try {
  await inspect(JSON.parse(fs.readFileSync(abs("verify-input.json"), "utf8")));
} catch (err) {
  process.stderr.write("BEND INPUT REJECTED: " + (err instanceof Error ? err.message : "cannot parse Bend inputs") + "\n");
  process.exitCode = 1;
}
