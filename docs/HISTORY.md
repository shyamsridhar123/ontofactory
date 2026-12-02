# History

This page lists designs that ontofactory used before, what replaced them and why, newest first. The README, the guides in this folder and DESIGN.md describe only the current design. Commit ids are in this repository. Paths such as `gates/MISSION.md` are in the workspace folder around it, `code-ontology/`.

| Date | Commit | Change |
| --- | --- | --- |
| 2026-12-02 | e74d614 | Decision-1.1 routes on the issue text alone, and links match no concept; rule version 8 |
| 2026-12-01 | 766cc40 | The typed-fact rule is retired; lane policy rule version 7 |
| 2026-12-01 | 0618645 | Routing hits need the whole name; rule version 6 |
| 2026-12-01 | a634968 | Decision-1.1 decides the lane from code-graph and ontology facts; rule version 5 |
| 2026-11-30 | 7099ce0 | Claude Code on Microsoft Foundry replaces the GitHub Copilot CLI |
| 2026-11-28 | 8264a62 | The typed-fact rule joins the lane policy; rule version 4 |
| 2026-11-28 | 53fccfa | Verify adds a test that fails on the base, frozen checks and flagged card rewrites |
| 2026-11-28 | 40c73c6 | The strictest lane policy and card D0; three router questions; Decision-1.1 in shadow; rule version 2 |
| 2026-11-28 | f707890 | The hash-chained factory log |
| 2026-11-26 | fec0d42 | First build |

## Facts in Decision-1.1's state

From a634968 until rule version 8, Decision-1.1 decided the lane from a JSON state of code-graph and ontology facts. The state held the issue and one fact for each DocType the issue named: its DocEvent handlers and their confirmed calls, its Currency and Percent fields, the roles that may read, write or submit it, and up to 10 contracts on the handlers. `state.routing_hits` picked the DocTypes. Route lines recorded the hits as `concepts` and the digest of the ontology built at the route base as `ontology_sha256`, and from 0618645 the facts' DocTypes as `state_facts`. Over 8,000 characters, the state lost the end of the body down to 2,000 characters, then fact entries, then whole facts.

Two preregistered evaluations on 2026-12-02 compared that state with the issue text alone. On 208 written Larkspur items both scored 97.1% (p = 1.0). On 201 real frappe/erpnext issues the facts scored 83.1% against 78.1% for the text, but another issue's facts also scored 83.1%, and through the lane policy, with every router rule in block mode, the three arms scored 84.6%, 85.1% and 85.6%. Over all 300 sampled real issues the facts cost 2.3 times the input tokens. The user decided "Drop the facts". Rule version 8 builds Decision-1.1's state as those evaluations built their text-only arm, builds no ontology for routing and records no concepts. The second evaluation removed screenshot markup from each body, and neither evaluation sent labels, so for an issue with screenshots or labels the factory's request is one that neither measured. [EVIDENCE.md](EVIDENCE.md#decision-11) has the figures and the limits of both tests.

The same change stopped links from matching concepts. In the real issues' raw text, screenshot markup, mostly GitHub attachment links, had added User facts to 87 of the 300 issues and Asset facts to 125. Briefs and impact lists use the same matcher, so links could put those DocTypes there too.

## The typed-fact rule

From 8264a62 until its retirement, the live lane was the strictest of three parts: the keyword rule, the router and the typed-fact rule. The typed-fact rule said proof when a Role node, or a Field node of fieldtype Currency or Percent, was among the issue's concept hits in the ontology built at the route base. It only raised a lane. It had no `[rules]` mode, and backend `rule` never read it. Route lines recorded `typed_fact_lane` and `typed_fact_hits`.

Three later changes narrowed it:

- 2e091f4: an abstention to proof got no card D0 when the typed-fact rule also said proof, because a no on D0 could not lower the lane.
- a634968: the rule stood down on every lane Decision-1.1 answered.
- 0618645: on such a lane it acted only on the hits that Decision-1.1's state did not hold, and route lines recorded the held hits as `typed_fact_in_state`.

It joined by replay-1's preregistered test. With the whole-name matcher of 0618645 it caught none of the labelled-proof rows the keyword rule misses, and each of its 5 hits on the 64 texts was already in Decision-1.1's state. The list of open items then read: "The money-or-role flag. It no longer catches anything the keyword rule misses, so you could drop it." The user asked to complete the open items, and rule version 7 removes the rule. An abstention that sets the proof lane now always gets card D0, and route lines no longer carry the `typed_fact_*` keys. [EVIDENCE.md](EVIDENCE.md#the-typed-fact-rule) has the figures.

Replay answers only the lines that the ontofactory commit given as `--at` wrote. Lines written while the rule existed still replay from a checkout of the commit that wrote them.

## Concept matching for routing

Replay-1 and rule versions 2 to 4 took the top 10 concept hits of `concepts_for_text`, with no score floor. Rule version 5 (a634968) counted a name when every word of it appeared anywhere in the text. That matched names from words spread over a text: "delivery addresses", "sales invoice" and "Warehouse users" named Delivery User and Sales User. Rule version 6 (0618645) counted a name only when the text said it whole, in order and side by side for a multi-word DocType or Role. A fixed score floor was rejected, because a score falls as its text grows. [EVIDENCE.md](EVIDENCE.md#routing-hits-and-the-facts-state) has the figures. Rule version 8 took concept matching out of routing.

## Decision-1.1 before it decided the lane

fec0d42 asked Decision-1.1 first, from the issue text, with the local model as a per-question fallback. Decision-1.1 was unreachable during the Larkspur runs of 2026-11-26 and 27: access was denied on the first day, and the endpoint variables were unset on the second. So all four Larkspur routes recorded backend `local` (ROUTING-AUDIT.md in the workspace).

From 40c73c6 until a634968, Decision-1.1 ran in shadow. Backend `auto` called it when `ONTOFACTORY_DECISION_ENDPOINT` was set, and the route line kept its reply under `md`, but the local model's answers set the lane. Decision-1.1 read the issue as plain text, with no code-graph or ontology facts. ROUTING-AUDIT.md (2026-12-01, at ontofactory 8613dbf) found that Decision-1.1 had never answered on a factory item.

a634968 made Decision-1.1 decide the lane from `router/state.py`'s JSON state of code-graph and ontology facts. A failed call now stops the route, so the local model never takes Decision-1.1's place unseen. 0618645 fixed what the reviewers found: the typed-fact evidence, the trimming order, the matcher and the replay checks.

## The GitHub Copilot CLI engine

Until 7099ce0, the agents ran in the GitHub Copilot CLI (`copilot -p`, JSON events), because the Claude CLI on the operator's machine was not signed in. The prompt went to a file under the gitignored `.ontofactory/cache/prompts/`. The stage's tool list mapped to Copilot permission rules, never `--allow-all-tools`. Metrics kept Copilot usage from 6dbf006, and agent lines in the factory log carried Copilot's token counts and premium requests. Mission gate checks 7 and 8 read engine evidence only from Copilot's JSONL.

The user chose Claude Code 2.1.295 on Microsoft Foundry: the deployment claude-opus-5, signed in through Entra ID with the operator's az login, and no Anthropic key. The design is `scratch/engine-claude-design.md`, revision 4. The gate change is in `gates/GATE_CHANGELOG.md`. 8613dbf fixed the adapter review's findings.

## Verify before the phase 2 fixes

Before 53fccfa, verify passed on the tests the branch's own implement agent wrote, and nothing stopped a smoke scenario from being rewritten after it failed. LFS-1 showed both. 53fccfa added a test that must fail on the base and pass on the branch, checks frozen at plan, a reviewer for any change to a frozen check, flagged card rewrites, and escaped-defect counts.

Until larkspur-erp 4bd73e0 (2026-11-28), Larkspur's `sandbox/test-app.sh` had no `--drop`, so Larkspur could not set `[tests] reset_command`, and verify could not name a test that fails on the base there.

## The first router

fec0d42 asked four questions. One of them, `needs_code_graph`, decided per item whether to load the code graph. It was undecided on 4 of 4 real items, and undecided meant load, so 40c73c6 dropped it. No router question now decides whether agents get the impact text. In fec0d42 the local model's features were word n-grams plus ontology concept hits. Since 40c73c6 it reads the issue text alone, because live concepts did not beat placebo concepts for it in replay-1. The first lane was the router's alone, and an undecided lane abstained to human. 40c73c6 added the keyword rule as a floor, the strictest lane policy, and abstention to proof with card D0.

## Before the factory log

Before f707890, `factory-runs/lifecycle.json` was the only run record. It keeps one record per stage, and a restart drops later records. So items that ran before the log have no route lines, and `experiments/rework-1/` counted the rework of LFS-1, LFS-3 and INC-9 from git and GitHub.

## The first design document

fec0d42's DESIGN.md was a draft for the build, dated 2026-11-26. It named the user as owner and set the scope that DESIGN.md still states. Its "Why this shape" list is now the design rules in DESIGN.md, with the figures in EVIDENCE.md.
