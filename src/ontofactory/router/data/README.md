# Router training data

`routing_train.jsonl` trains the local router (`ontofactory.router.local`). One JSON object per
line. `routing_heldout.jsonl` is the held-out evaluation set, and the router code never trains on
it. Two Claude Opus 5.5 agents of one build session wrote the two files on 2026-11-26, and the one
that wrote the held-out file was told not to read `routing_train.jsonl`. Git records both in one
commit (fec0d42) made from the operator's account with Claude Opus 5.5 as co-author. The held-out
rows are kept apart from the training rows, but they come from the same model and session, not
from another author.

## Record schema

```json
{"id": "rt-001", "title": "...", "body": "...", "labels": ["bug"], "concepts": ["DocType:Sales Order"],
 "work_type": "feature", "lane": "proof", "needs_code_graph": true, "touches_money_or_access": true}
```

- `labels` are GitHub issue labels (list of strings, may be empty).
- `concepts` are ontology node ids in the `cls:key` scheme of DESIGN.md (may be empty).
- The four targets are top-level keys. `policy.load_examples` also accepts them nested under
  `targets`, `expected`, `gold`, `answers` or a `labels` object, accepts the item text under
  `work_item`, `item` or `input`, and accepts noul targets as `true`/`false` or `"yes"`/`"no"`.

The model cache is keyed by a sha256 of this file plus the source of `features.py` and
`local.py`, so editing any of them retrains on the next `route()` call.

## Labeling rubric

`work_type`
- feature: asks for new behavior or a change to behavior that works as designed today.
- bug: behavior is wrong compared with what users or the documentation expect, and there is no
  ongoing production outage.
- incident: production is degraded or down now or was just hit, or a security event is in
  progress. Mitigation comes first.
- question: asks for information, an explanation or advice. No change requested yet.
- chore: maintenance with no intended behavior change (upgrades, refactors, CI, docs, tests,
  typo and copy fixes, renames, cleanup, admin tasks).

`lane`
- proof: the change alters logic that decides money or access (prices, discounts, taxes, totals,
  rounding, invoices, payments, refunds, credit, ledger postings, payroll, approvals, roles,
  permissions, authentication, sessions, data visibility). A refactor or SDK upgrade on such a
  code path is proof too, because it can change amounts or access while claiming not to.
- test: an ordinary code change that normal tests cover.
- human: a person must decide or act before code: policy or business decisions, vague or
  conflicting requests, work that needs no code (questions, admin tasks, data fixes, legal and
  vendor matters), and incidents that need coordination (data exposure, leaked secrets).

`needs_code_graph`: true when the change or question needs cross-module impact analysis (a
shared function, a DocType or field used in several places, hooks or submit events, renames and
upgrades that cross modules, failures whose cause may sit in another service). False for work
local to one file, screen, template, report or config value. The router has asked no such question
since phase 2 (the impact text is always attached), so training and evaluation skip this column.

`touches_money_or_access`: true when the requested change can alter an amount of money or who
can see or do what. Mentioning such words is not enough.

Consistency rules enforced on every row: `lane=proof` implies `touches_money_or_access=true`, and
`lane=test` implies `touches_money_or_access=false` (the policy would escalate it to proof).
`lane=human` rows take either value.

## Contents

315 rows. work_type: 103 feature, 83 bug, 50 chore, 38 incident, 41 question. lane: 104 proof,
143 test, 68 human. needs_code_graph true on 133. touches_money_or_access true on 121. 133 rows
carry ontology concepts (ERP items), 188 carry GitHub labels. Domains: ERP, SaaS products,
internal tools, infrastructure.

Adversarial lookalikes use money or access words without changing that logic, for example
rt-068 (typo "Pirce List" in a label), rt-048 (sort the item list by price), rt-064 (misaligned
Pay now button), rt-143 (ARIA role), rt-170 (design tokens), rt-206 (CI "Permission denied" on a
cache folder), rt-208 (access log rotation), rt-221 (pod restarts in a payments namespace) and
rt-234 (wrong total in a confirmation email while the charge is right). Indirect phrasings go
the other way, for example rt-036 (paying the same supplier bill twice), rt-037 (a leaver kept
the finance workspace), rt-038 (`perms??`) and rt-125 (an intern found the salary sheet in
search). A few rows carry a misleading GitHub label (rt-233, rt-234).

ERP concept ids were assigned by hand to resemble what `ontology.query.concepts_for_text` would
return; each DocType and field id was checked against the ERPNext v16 and Frappe DocType JSON
extracted from the sandbox image. They were not produced by the ontology code.

## Leakage control

The live test runs the factory on a fictitious firm. No row names that firm or its product
line. The author knew the live run includes a sales-order discount-approval feature, so no row
pairs Sales Order with discount approval; approval and discount rows use other documents
(Quotation, Purchase Order, Journal Entry, Pricing Rule, Sales Invoice).

## Caveats

- Single author. One AI coding agent wrote and labeled every row in one session. Labels were not
  double-coded and no inter-annotator agreement was measured, so label noise is unknown. Several
  rows sit on rubric boundaries (bug versus incident, chore versus human for admin tasks).
- Synthetic text. Rows read like GitHub issues but are not real issues, and the class balance
  is the author's choice, not a sample of any real backlog.
- Five-fold cross-validation on this file with the shipped trainer settings (one run, seed 1;
  each fold trains on 252 rows, about 200 after the calibration split): accuracy work_type 0.61,
  lane 0.81, needs_code_graph 0.70, touches_money_or_access 0.86; macro-F1 0.63, 0.78, 0.68,
  0.84; ECE 0.12, 0.10, 0.11, 0.09; abstain rate 0.39. Accuracy on decided answers only: 0.75,
  0.90, 0.81, 0.94. These numbers come from the same author's distribution and are an upper
  bound on what to expect elsewhere. `python -m ontofactory.router.eval` reports the held-out
  numbers.
- The temperature for each question is fitted on one stratified validation split of about 60
  rows, so it moves noticeably with the split.
