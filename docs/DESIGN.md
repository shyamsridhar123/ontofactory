# ontofactory design

Status: draft for build, 2026-11-26. Owner: the user. Scope: a software factory that combines an
AST graph, a lifecycle ontology, and a decision-model router, with Proof-Driven Development (PDD)
gates borrowed from GitHub Next's PDD Kit. Test bed: the fictitious Larkspur Field Supply Co.
running ERPNext v16 (repo `larkspur-erp`).

## Why this shape (evidence the design must respect)

These come from the user's own measurements (TokenMaster, ATV-FDE) and the research digest in
`../artifacts/ast-ontology-routing-research/`. Each one is a design constraint, not a slogan.

1. Graph context helps on multi-hop and impact questions and can cost more on short lookups
   (Express: grep 15/15, graphify arm +78.8% cost; Django multi-hop: -72% input tokens, confounded
   with a prompt nudge). So the router once decided per work item whether to load graph context.
   Phase 2 dropped that question: it was undecided on 4 of 4 real items, and undecided meant load.
   Impact text is now always attached, nearest first by hop count, within 400 tokens.
2. A compact brief built from the code graph reached the prompt and cut tokens 15.3%
   (pre-registered, 96 sessions). So the ontology feeds a short brief into the plan, implement,
   review and fix prompts (fix.md has no slot for it, so the runner appends it to the fix prompt as
   a section of its own; fix.md has an impact slot since phase 2).
3. Stateless per-turn routing made unneeded mid-session changes and failed certification.
   So routing runs once per work item at stage boundaries and the decision is stored.
4. ATV-FDE v1: 776 green tests while the ontology never reached the prompt and actions never ran.
   So the ontology must (a) feed prompts, (b) drive routing and impact analysis, and (c) be measured
   against a no-ontology control.
5. ATV-FDE v2: business concepts (Approval Threshold, Credit Hold) matched no table. Metadata alone
   misses policy concepts, so requirements and decision cards enter the ontology too.
6. graphify 0.9.17 found 51/56 Django callers, 0.9.91 found 56/56. Pin graphifyy>=0.9.91 in the
   factory's own environment; never upgrade the user's global tool install.
7. DarkFactory records no outcome metrics. The factory records stage timings, routing confidence,
   verification coverage, mutation score, CI result, deploy result, smoke result, and post-deploy
   incidents for every work item.

## PDD Kit mapping

PDD Kit (GitHub Next + Microsoft Research, research prototype, Nov 2026) has no public package; it
runs inside Chopin and proves Rust with Verus. ERPNext is Python. The factory keeps PDD's artifacts
and gates and swaps the prover per language:

| PDD Kit element | ontofactory element |
| --- | --- |
| Plain-language requirements | `WorkItem` from a GitHub issue; requirements R1..Rn in `intent.md` |
| Decision cards | `specs/<id>/decision-cards.md`; the run stops until each card has an answer and an approver |
| Intent artifact | `specs/<id>/intent.md` (requirements in the user's words, intent map R -> clauses) |
| Spec landscape (proved vs trusted) | `ontofactory plan` writes it; `ontofactory receipt` fills it with evidence |
| Formal spec (`requires` / `ensures`) | `specs/<id>/contracts.py`: executable clauses over inputs and result |
| Trusted boundary with assumed contract | `Trusted(...)` entries, each paired with a named test |
| Verus check | exhaustive check over finite domains (a proof for deterministic pure code), CrossHair when installed, Verus for Rust crates when installed |
| LLM verifier for uncovered requirements | `prove` lists requirements with neither a proved clause nor a passing test |
| Mutation check per `ensures` clause | AST mutants of the target; every clause must kill at least one mutant |
| PR as receipt | PR body section `## Receipt` with proved / checked / trusted labels |
| CI runs the check | larkspur-erp `factory-verify` workflow runs `ontofactory prove --ci --no-trusted-run`; the `Server` job runs the trusted-boundary tests on a real site |

Labels mean exactly this: **proved** = every input in a declared finite domain checked (or Verus
proof); **checked** = property-based or symbolic search found no counterexample (not a proof);
**trusted** = assumed contract at a boundary we do not verify, paired with a test; **uncovered** = no
evidence. A green receipt on a wrong spec is worse than no receipt, so decision cards come first.

## Package layout (Python >= 3.11, stdlib core)

```
src/ontofactory/
  cli.py              argparse entry: index | ontology | route | plan | prove | receipt | brief | run | metrics | replay | check
  config.py           load <repo>/.ontofactory/config.toml (tomllib) -> Config dataclass
  pyast.py            stdlib ast facts for Python files
  ast_index.py        code graph: graphify adapter (subprocess, optional) + pyast fallback
  ontology/
    schema.py         classes, relations, allowed (class, relation, class) triples, required props
    store.py          Ontology graph: nodes/edges, provenance, status, validate(), load/save JSON
    frappe.py         Frappe DocType JSON + hooks.py -> domain concepts and mappings
    build.py          orchestrates: metadata + code graph + specs -> ontology; confirm-or-drop rule
    query.py          concepts_for_text, impact(symbol), trace(requirement), neighbors
    brief.py          <= N-token brief for an agent prompt
  router/
    contract.py       typed questions (choice, noul), answers with probabilities, thresholds, abstain
    features.py       text + ontology features
    local.py          stdlib multinomial logistic regression + temperature scaling; train/predict/save
    md1.py            Microsoft-Decision-1.1 systemone backend (Entra via az CLI or api-key)
    state.py          routing_hits (the routing path's concept matcher) and routing_state (Decision-1.1's state)
    policy.py         SDLC questions, the lane policy, thresholds; route(work_item, hits, onto=) -> RoutingDecision
    eval.py           accuracy, macro-F1, ECE, abstain rate on a held-out file; replay of any lane policy
                      with unsafe misses (Wilson 95%), human stops and exact McNemar pairs
    data/routing_train.jsonl, routing_heldout.jsonl
  pdd/
    spec.py           DSL: Spec, requires, ensures, finite domains, Trusted, relational clauses
    verify.py         exhaustive | property (hypothesis, optional) | symbolic (crosshair, optional) | verus (optional)
    mutate.py         AST mutation operators, per-clause kill matrix, equivalent-mutant detection on finite domains
    landscape.py      requirement -> evidence status table
    receipt.py        Markdown receipt for the PR body; JSON receipt for the ontology
    intent.py         intent.md + decision-cards.md parsing and validation (all cards answered?)
  engine/
    claude.py         headless Claude Code adapter (`claude -p`, stream-json events) on Microsoft Foundry
    github.py         gh wrapper: issue view/comment/label, pr create/view/checks/merge, commit statuses
    prompts/          plan.md, plan_test.md, review_intent.md, review_overpromise.md, plan_checks.md, implement.md,
                      implement_test.md, fix.md, review_check.md
  lifecycle/
    model.py          WorkItem, Stage, Run records; lifecycle.json schema (see below)
    runner.py         stage machine and resume
    attempts.py       the factory log: hash-chained factory-runs/attempts.jsonl (see below)
    replay.py         `ontofactory replay`: recompute logged decisions from the record and git objects
    check.py          `ontofactory check`: the seven rules verify runs on base..verified head
    integrity.py      test integrity, the tests a branch adds or changes, and the checks frozen with a spec
    metrics.py        per-item and per-run metrics, escaped defects
tests/                pytest; no network; engine and gh mocked
```

Core runtime has no third-party dependency. Optional extra: `verify` (hypothesis). CrossHair and
graphify (>= 0.9.91, checked at run time) are found through `[tools]` in the config or PATH; this
checkout keeps pinned installs in its gitignored `.tools/` directory, so the user's global tool
installs are never touched. Dev: pytest, hypothesis.

## Interfaces

### Ontology (`ontology/schema.py`, `store.py`)

Node: `{"id": str, "cls": str, "label": str, "props": dict, "prov": {"source": str, "ref": str}, "status": "proposed"|"confirmed"|"certified"|"ambiguous", "confidence": float}`

Edge: `{"src": str, "rel": str, "dst": str, "prov": {...}, "status": ..., "confidence": float}`

Classes: `DocType, Field, Role, Module, Symbol, DocEvent, WorkItem, Requirement, DecisionCard, Contract, Trusted, Test, Verification, Mutant, Receipt, RoutingDecision, PullRequest, Deployment, Incident`.

Allowed triples (anything else fails `validate()`):

```
DocType hasField Field          Field linksTo DocType          DocType hasChild DocType
Role canRead DocType            Role canWrite DocType          Role canSubmit DocType
Module defines Symbol           Symbol calls Symbol            Module imports Module
Symbol implements DocType       Symbol handles DocEvent        DocEvent on DocType
Symbol readsField Field         Symbol writesField Field
WorkItem states Requirement     DecisionCard resolves Requirement
Requirement refinedBy Contract  Contract constrains Symbol     Requirement concerns DocType
Requirement concerns Field      Trusted guards Symbol          Test verifies Contract
Test verifies Trusted           Verification evidences Contract Mutant mutates Symbol
Mutant killedBy Contract        Receipt covers Requirement     RoutingDecision routes WorkItem
PullRequest implements WorkItem Deployment includes PullRequest Incident observedIn Deployment
Incident opens WorkItem         Incident suspects PullRequest
```

Id scheme: `cls:key`, e.g. `DocType:Sales Order`, `Field:Sales Order.additional_discount_percentage`,
`Symbol:larkspur.policy.discount.required_approval`, `Requirement:LFS-1.R2`, `Contract:LFS-1.C3`.

Field props: `doctype`, `fieldname`, `fieldtype`, `options` when set, `custom` for a custom field, and each of
`no_copy`, `allow_on_submit`, `reqd`, `read_only`, `permlevel`, `set_only_once`, `fetch_from`, `default` and
`unique` that the definition states, an explicit 0 included, so a rule can tell a stated 0 from a default.
Custom fields come from `fixtures/custom_field.json` and from literal `create_custom_fields` calls under
`code_paths`. `readsField` and `writesField` come from attribute access (and `get`, `set`, `db_set`,
`append` with a literal name) on a hook handler's doc, on the child rows it loops over (`for row in doc.items`
reads the child DocType through the Table field's options) and in the module functions either is passed to.

Status rule (the NVIDIA Auto Ontology rule): an edge proposed by an LLM or by name matching starts
`proposed`; `build.py` promotes it to `confirmed` only when a deterministic check passes (the field
exists in DocType metadata, the handler resolves to a symbol in the AST, the test exists and ran);
it drops proposed edges that fail. `certified` requires a recorded human approver. graphify labels
map EXTRACTED -> confirmed, INFERRED -> proposed, AMBIGUOUS -> ambiguous.

`Ontology` API: `add_node(...)`, `add_edge(...)`, `get(id)`, `out(id, rel=None)`, `inn(id, rel=None)`,
`validate() -> list[str]`, `save(path)`, `load(path)`, `stats() -> dict`, `merge(other)`.

`query.py`: `concepts_for_text(onto, text, whole=False) -> list[(node_id, score)]` (labels, field names,
synonyms, case and plural folding; each hit is a `Hit` that keeps the node's `fieldtype` for the typed-fact
rule; `whole=True` keeps the hits whose whole name the text says, as a phrase for a multi-word DocType or Role,
and a Field only on the DocType the text names best, which the router reads);
`impact(onto, symbol_id, depth=3) -> dict` (callers, DocTypes, requirements,
contracts, tests); `trace(onto, requirement_id) -> dict`.

`brief.py`: `brief(onto, work_item_text, max_tokens=400) -> str`, token estimate = chars/4.

### Router (`router/contract.py`, `state.py`, `policy.py`)

```python
Question(name, type: "choice"|"noul", instructions, criteria: dict[str, str])
Answer(name, choice: str|None, probabilities: dict[str, float], p_yes: float|None, decided: bool, backend: str)
RoutingDecision(work_item_id, answers: dict[str, Answer], lane, work_type, load_graph: bool, abstained: bool, reasons: list[str],
                provenance: dict, lane_source: str|None, router_lane: str|None, keyword_lane: str|None)
```

Questions (one call per work item):
- `work_type` choice: feature, bug, incident, question, chore
- `lane` choice: proof (money, approvals, pricing, permissions logic), test (ordinary change), human (needs a person: policy, ambiguity, no code)
- `touches_money_or_access` noul

`needs_code_graph` left in phase 2 (undecided on 4 of 4 real items), so `load_graph` is always true.

Thresholds (config, defaults): choice decided when top p >= 0.70; noul yes >= 0.80, no <= 0.20,
else undecided. The router's lane: an undecided `lane` whose top answer is human abstains to
`human`; any other undecided `lane`, or an undecided `touches_money_or_access`, abstains to `proof`,
where plan adds card D0 ("Does this change alter money or access logic?") and a person's no at
decide moves the item to `test` (no D0 when the typed-fact rule says proof too, below);
`touches_money_or_access=yes` with `lane=test` escalates to `proof`.
The live lane is the strictest (test, proof, human) of the router's lane, `policy.keyword_lane`,
the lean factory's rule, and the typed-fact rule's lane, and `lane_source` names the part that set it:
`keyword` (ties included, since the lean factory has that lane too), `router`, `abstention` or
`typed-fact`. `[rules]` turns each part of the router's side on or
off: a router lane above the keyword rule's acts while `router-escalation` (for an abstention,
`strictest-path-abstention`) is in block mode, the default; a router lane below it is a router
downgrade, logged in shadow (the default) and acted on only in block mode, which waits for the public
replay to clear it. A plan_test or implement_test agent's `RESULT: needs proof lane` moves the item to
proof, and so do R-MONEY and R-ACCESS acting in the test lane.

The typed-fact rule (`policy.typed_fact_hits`, as replay-1 ran it in
`experiments/replay-1/make_replay_1.py:112-117`) says proof when a Role node, or a Field node of
fieldtype Currency or Percent, is among the routing hits (`state.routing_hits`, below) of the issue text
in the ontology built at the route base, and test otherwise. On a lane Decision-1.1 answered it acts only on
the hits its state does not hold (`state.in_state`: a role with a permission on a DocType of the state, or a
money field of one, was in front of Decision-1.1); the route line records the hits it held as
`typed_fact_in_state`, and `typed_fact_lane` and `typed_fact_hits` count only the hits the rule acted on. It
joined the policy by MISSION's
preregistered test (phase 2, "Lane policy"): it joins if replay-1 shows it catching labelled-proof rows
the keyword rule misses while sending under half the labelled test rows to proof. On replay-1's 60
held-out rows the keyword rule misses 4 of the 21 labelled-proof rows (heldout-008 and heldout-024 go
to test, heldout-002 and heldout-032 to human); the typed-fact rule sends 2 of those 4, heldout-002
and heldout-008, to proof, and 7 of the 23 labelled test rows, under half. It raises the lane the rest
of the policy gives with no hits only when its own lane is strictly stricter, and then `lane_source` is
`typed-fact`; a tie keeps the source. A tie with an abstention to proof gets no card D0
(`Runner._abstained`): the live lane is the stricter of the no-hit lane, D0 included, and the typed-fact
lane, so a no could not lower it, and the route line's reasons say so. It has no `[rules]` mode, and
backend `rule` never reads it. Its cost on today's policy: against the text-only lane it raises 5 of
the 60 held-out rows from test to proof, heldout-012, 017, 021, 045 and 055, 3 labelled test and 2
labelled human, on hits such as the Maintenance User, HR Manager and System Manager roles and the
Currency field Shipping Rule.shipping_amount. Its gain: the text-only lane sends no labelled proof row
straight to test, but it keeps heldout-008 and heldout-024 in proof only by abstention, where a no on
card D0 would move them to test; the rule holds heldout-008 in proof, with no D0 card. That catch rests
on two Role nodes whose only terms are plain words, Role:All ("all three teams") and Role:Employee ("An
employee in Facilities"); Role:All is also one of heldout-021's hits ("with all its tasks"). Those
figures are replay-1's, with the old matcher (the top 10 `concepts_for_text` hits, no floor). With the
routing hits (rule version 6) the rule says proof on 3 of the 60 rows, against 25 before: heldout-027 and
054, labelled proof (Sales Manager), and heldout-007, labelled test (Accounts Manager, from "Account
managers"). The keyword rule already says proof on all three, so with the default modes it moves no lane
there, and it catches none of the 4 labelled-proof rows the keyword rule misses. Rule version 5, whose hits
needed every word of a name anywhere in the text, also caught heldout-002 (Delivery User and Sales User, from
"delivery addresses", "sales invoice" and "Warehouse users"), 014 (System Manager), 019 (Customer Credit
Limit's credit_limit) and 040 (Accounts User), each from words spread over the text, and 051 (the amount
field of Payment Ledger Entry, a DocType the text names only in part). On the Larkspur items it says proof for LFS-1 (Sales Manager) and INC-9 (Sales User, which its
steps name), and test for LFS-2 and LFS-3. The route line
records the typed-fact lane and the ids of the hits that made it proof (`typed_fact_lane`, `typed_fact_hits`).

Routing hits (`state.routing_hits`) are `concepts_for_text(..., whole=True)` less Frappe's automatic and
catch-all roles (All, Guest, Desk User, Employee), which a text names for reasons of its own ("all three
teams"). A node counts only when the text says its whole name: every word of the name is in the text, and for
a multi-word DocType or Role in order and side by side (stopwords aside), so "Sales" in LFS-2's signature line
and "order about 400 packs" do not name Sales Order, and "the factory's first build of this item" does not name
Sales Order Item. A Field counts only on the DocType the text names best of those it names whole, so a field
never brings in a DocType the text does not name: "Make the ops dashboard better" names no DocType, and
Vehicle.make and User.dashboard are no hits. A fixed score cannot be the floor, because a score falls as its
text grows: Sales Order's whole name scores 0.1402 in LFS-2, 0.1176 in LFS-1,
0.0925 in LFS-3 and 0.0731 in INC-9 (57, 87, 185 and 245 words) in the ontology at larkspur-erp 7d9cb27. A
fixed floor that keeps Sales Order in those four issues, 0.0731, lets through a median of 22 DocTypes per
text over them and replay-1's 60 held-out rows (71 at most), most of them matched on one word of a longer
name; the whole-name rule lets through a median of 2 (5 at most) and keeps Sales Order in LFS-1, LFS-3 and
INC-9, the three that name it.

The routing state (`state.routing_state(work_item, onto)`) is `{"item": {id, title, body, labels},
"facts": [...]}`, with one fact per DocType a routing hit names (a DocType hit, or the DocType of a Field
hit), in the order of the hits, where a longer, rarer name scores higher: `doctype`; `handlers`, one per
DocEvent handler from the ontology's `handles` and `on` edges, with its `events` and its confirmed code-graph
`calls`, callees that contracts constrain or that read or write a field first, then other app code (what a
code-graph module defines), then framework code; `money_fields`, its Currency and Percent fields with
`field`, `label` and `fieldtype`, plus those of other DocTypes (a child table's, named `DocType.field`) that
the handlers or their callees read or write, the touched ones first (`read_by`, `written_by`) and a `base_`
field that mirrors another in the company's currency last; `roles`, each role with `canRead`, `canWrite` or
`canSubmit` on it and its `permissions`; and `contracts`, the first 10 that constrain a handler or a callee.
A DocType that holds no money and runs no handler gets a fact only when a role the text names may read, write
or submit it ("Restrict write access on Price List to the Sales Manager role" keeps Price List): on those 64
texts such DocTypes are 64 of the 112 the hits name, most often Page, Report, File and Account, named by words
meant another way ("product pages", "disabled accounts"), and one keeps a fact (heldout-007's Account, through
Accounts Manager). The 64 texts get 48 facts, 34 texts at least one. 41 of the 48 come from one-word names
(Customer 13, Item 6, User 5), and such a name in an everyday phrase gets a fact too: "Fix broken links in the
user guide" gets User and "this item" in LFS-3 gets Item. A rule that counted a one-word name only with a
field or role hit on the same DocType would cut the facts on the held-out rows labelled
touches_money_or_access true from 27 (on 20 of 31 rows) to 7 (on 6), and on the rows labelled false from 16
(on 11 of 29) to 6 (on 5), so it was not adopted; that "facts" is empty for an off-domain text holds only when
the text names no such DocType. The state is deterministic, JSON-serializable and at most 8000 characters of
canonical JSON (`sort_keys`, separators `,` and `:`, `ensure_ascii` false). When longer, the end of the body
goes first, down to 2000 characters, then an entry at a time from the end of the longest money-field list,
then contracts, roles, calls and handlers, then whole facts from the last, then the rest of the body, and
`trimmed` counts what went by kind (the body in characters). On the 64 texts no state is trimmed (LFS-3's, the
longest, is 6348 characters); LFS-1 with any log pasted under it keeps every fact, and the body gives way. At
larkspur-erp 7d9cb27, LFS-1's state names Sales Order alone: check_discount_transition on five events with
its nine calls, measure_discount (which reads fields) and `larkspur.discount_policy.discount_decision` (which
20 contracts constrain) first; 10 of those 20 contracts; 22 money fields, discount_amount and Sales Order
Item.rate first, which measure_discount reads, and the seven `base_` mirrors last; five roles with 11
permissions.

Backends: `local` (trained on `data/routing_train.jsonl`, features = word n-grams; it reads the
issue text alone, since live concepts did not beat placebo concepts in replay-1, 2 to 0 discordant
pairs, p 0.5), `rule` (the lean factory's router: `policy.keyword_route`, the keyword lane with every
answer the rule's, no model, no ontology and no service), and Microsoft-Decision-1.1 (`md1`, or `auto`,
the default, when `ONTOFACTORY_DECISION_ENDPOINT` is set; `systemone` route, `model` =
`ONTOFACTORY_DECISION_DEPLOYMENT`, auth from `az account get-access-token --resource
https://cognitiveservices.azure.com`, with `--tenant` from `ONTOFACTORY_DECISION_TENANT` when that is
set, or `ONTOFACTORY_DECISION_API_KEY`). Decision-1.1 answers the three questions from the routing state,
sent as a JSON object (Microsoft Learn: the state can be text or JSON), and each question it answers usably
is decided from its probabilities with the thresholds (answer backend `md1`). A question it leaves
unusable falls back to the local model (backend `local`), with a reason line saying so. A reply whose
error is set, or that answers no question usably (a change to the reply's format would do that), raises
`Md1Error`, so the route stage fails and no other model sets the lane; `md1` with no
endpoint raises `ValueError`. Its lane goes through the same `[rules]` modes as the local model's, so with
the defaults it can raise the keyword rule's lane but not lower it, and with `router-downgrade` in block
mode it stands both ways. The provenance keeps the reply under `md` (answers with noul criteria keyed true
and false, each choice answer's confidence, the model the reply names), `state_sha256`, the sha256 of
the state's canonical JSON, `state_facts` and `state_trimmed`, the DocTypes of its facts and what trimming
cut, so a route line shows what Decision-1.1 had without a rebuild, and `typed_fact_in_state`. One live call on
LFS-1 at larkspur-erp 7d9cb27 (2026-12-01) answered lane proof
0.993, touches money or access 0.967 and work type feature 0.973, naming model microsoft-decision-1.1.

The router ignores `lane:` and `type:` labels on the issue: route posts its own answers there, and
routing the issue again must not read them back.

### PDD (`pdd/spec.py`)

```python
spec = Spec(target="larkspur.policy.discount:required_approval", item="LFS-1")
spec.domain(discount_bp=finite(range(0, 10001)), roles=finite(subsets(["Sales User", ...])))
@spec.requires("R1")                     # precondition over inputs
def in_range(discount_bp, roles): ...
@spec.ensures("C1", requirement="R1", text="<= 10% needs no approval")
def c1(discount_bp, roles, result): ...
@spec.ensures("C5", requirement="R3", text="more discount never needs less approval", relational=True)
def c5(call, discount_bp, roles): return call(discount_bp, roles) <= call(min(discount_bp + 1, 10000), roles)
spec.trusted("T1", guards="frappe.get_roles", assumes="returns the session user's roles", test="tests/test_roles.py::test_get_roles_contract")
```

`verify(spec, method="auto") -> SpecResult` with per-clause `ClauseResult(clause, status: proved|checked|refuted|error, method, inputs_checked, counterexample)`.
`auto`: exhaustive when the product of finite domains <= 2,000,000, else property (hypothesis) when
installed, else random sampling labeled `checked (sampled)`.

`mutation_check(spec) -> MutationReport(mutants, killed, equivalent, survived, per_clause_kills, vacuous_clauses)`.
Operators: comparison swap, boundary shift (+/-1 on int constants), boolean and/or swap, unary not
removal, return-value swap among returned names, branch deletion. On fully finite domains a mutant
whose outputs equal the original's everywhere is `equivalent`, not a spec gap.

`receipt(spec_result, mutation_report, trusted_results, requirements) -> (markdown, json)`.

### Engine

`ClaudeEngine(command, model, max_turns).run(prompt, cwd, allowed_tools, max_turns=, timeout=) -> EngineResult` runs Claude Code 2.1.295, the build whose sha256 `engine/claude.py` pins, on the Microsoft Foundry deployment `model` names, with the argv and child environment of every call recorded before mission gate version 2 froze (scratch/engine-claude-design.md, revision 4): `claude -p --output-format stream-json --verbose --permission-mode manual --permission-prompts none --restricted --safe-mode --strict-mcp-config --no-session-persistence`, `--tools` and `--allowedTools` from the stage's list, `git`, `gh`, `docker`, `curl` and `wget` denied, `--max-budget-usd 10`, the prompt on stdin and a fresh `CLAUDE_CONFIG_DIR` per call. The child environment is an allowlist plus `CLAUDE_CODE_USE_FOUNDRY=1`, `ANTHROPIC_FOUNDRY_RESOURCE` and `AZURE_TOKEN_CREDENTIALS=dev`, so Claude Code signs in through the operator's az login and no key. A call starts nothing while a key, token, gateway or other host variable is set, the resource (`foundry_resource`, else `ANTHROPIC_FOUNDRY_RESOURCE`) is not a bare resource name, the binary's sha256 differs, managed settings would reach it, az's default account is in another tenant than `azure_tenant` (else `ONTOFACTORY_ENGINE_TENANT`), or a process an earlier call left, in this process or an earlier one, still runs or cannot be checked because the process list cannot be read; a `.cmd` or `.bat` shim is refused. `parse_stream` reads stdout as mission gate version 2's `claude_events` does, split on LF only: the CLI version from the init event, the model ids from the assistant events and every `modelUsage` key, and the four token counts and `total_cost_usd` of the last accounting record. The prompt is written from a thread of its own and stdout and stderr are read as they arrive, so the time limit holds while Windows writes stdin, and a process that inherited a pipe cannot keep a finished call open. On the time limit the process tree is killed and the partial stdout kept; processes started during the call whose command line names its folder are killed after it, and any that outlive the kill, the call's own process included, refuse later calls until a process list shows them gone.

### Test-integrity guard

Before every verification attempt (both lanes, including after each fix), `lifecycle/integrity.py` compares the item branch with its merge base on the default branch and refuses the stage if a test file was deleted or moved, a `test_` function disappeared, or skip or expected-failure markers were added. Evidence: a 2026 migration benchmark (FreshBrew) found agents passing builds by deleting tests or modules. Removing an obsolete test is a decision for a person.

Three more verification fixes, shared by both pilot arms (gates/MISSION.md, phase 2), answer the critic's failure modes on LFS-1, whose receipts went green on tests its own implement agent wrote and whose smoke scenarios were rewritten after they failed:

- A test that fails on the base. Once the tests pass, verify runs each test the branch adds or changes (`integrity.changed_tests`, read from git objects) on its own with `[tests] trusted_command`, at the head and then at the base with the branch's test-side files laid over it, between two runs of `[tests] reset_command`, until one fails at the base. The receipt names it; without one, verify fails that attempt and the fix agent is told to write one.
- Checks frozen before code. In the proof lane, a separate agent call (`plan_checks.md`) writes the trusted-boundary tests and smoke scenarios the spec names, after the planning agents and before decide, and may write nothing else. `specs/<id>/checks.json` holds their digests and sits inside the spec hash decide freezes. At verify, `integrity.frozen_check_edits` lists each check that changed since, with its assertion floor (`integrity.weaker`: a function gone, fewer assertions, a new skip marker). A change below the floor is refused; any other goes to a reviewer agent (`review_check.md`) that reads both versions and can change nothing, and only `RESULT: same strength` accepts it.
- Requirements a card rewrote. `pdd.intent.rewrites` flags a requirement whose card a person answered with something other than the option the planner recommended, or with no option, and the receipt lists them for the issue author, not the approver of record, to accept.
`GitHub` wraps `gh` with JSON output; every call is logged to the run record.

### lifecycle.json (consumed by the acceptance gate; do not change field names)

```json
{"version": 1, "repo": "shyamsridhar123/larkspur-erp", "items": [
  {"id": "LFS-1", "type": "feature", "title": "...", "issue_url": "https://github.com/.../issues/1",
   "route": {"lane": "proof", "work_type": "feature", "load_graph": true, "abstained": false,
             "backend": "local", "probabilities": {"lane": {"proof": 0.91, "test": 0.07, "human": 0.02}}},
   "stages": [{"name": "intake", "status": "passed", "started_at": "...", "finished_at": "...", "evidence": "..."}],
   "pr_url": "https://github.com/.../pull/3", "receipt": {"proved": 5, "checked": 1, "trusted": 2, "uncovered": 0},
   "metrics": {"lead_time_s": 0, "agent_cost_usd": 0, "mutation_score": 0.0}}]}
```

Stage names, in order: `intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy, smoke`.
`human`-lane items stop after `route` (plus a comment on the issue). Incidents add `observe` before
`intake` and record `suspects` (the PR the incident points to).

### factory-runs/attempts.jsonl (the factory log)

lifecycle.json keeps one record per stage, and a restart drops the later records. The factory log
keeps every attempt: one JSON line per stage attempt, route decision, agent call, human action
(card answers, lane assignment, override, approval), push, CI round and end of an item, in the format
`gates/MISSION.md` fixes under "Factory log". Each line carries `seq`, the sha256 of the line
before it (`prev`), the ontofactory commit that wrote it and the commit its status goes on (the
route base until the item pushes, then the pushed head). The runner writes a line wherever it
changes lifecycle.json, and `attempts.append` refuses, before writing, any line the mission gate's
log reader would refuse. A runner pins the ontofactory commit it starts from: it refuses to start
from a checkout with uncommitted changes or one whose HEAD moved after the process imported the
runner, and it stops appending once the checkout moves. It refuses to append to a log whose chain is
broken, and it refuses an item that pushed to `factory/<item>` before it had a line, because GitHub
keeps those pushes and the log cannot. An item routed before the log began has no route line naming
its issue, so it gets no lane label and no resume until it restarts from intake. Restarting a
human-lane item from intake or route is a person sending it on, so an `override` human line comes
before the new route; a re-route that would put a planned item in the human lane fails, because the
log could never show a person's lane before that item's first plan.
run() writes an item's end line when the last stage it ran failed or left nothing to run: delivered
once merged, else stopped. `Runner.end` writes the end line of a run that ended outside run(),
stopped for a cap or a stop rule and infra for an infrastructure failure, and refuses a merged item.
The last end line of an item counts.
Before the next stage starts it posts each line's sha256 as an `ontofactory/log/<item>` commit
status; a commit GitHub lacks goes to `refs/ontofactory/<item>/<sha>` first, and so does the commit of
a fix line, which check 4 compares with the head a block rule failed. A stage appends all of
its agent lines before it posts their statuses, so a status GitHub refuses costs no line; the next
run posts every missing status before its first stage. Route lines carry the issue text as the
router read it, the probabilities and the router's provenance (training digest, feature and rule
versions, thresholds, a digest of the question wording, labels, the routing hits of the ontology built
at the base, the typed-fact lane and the ids of the hits that made it proof, who answered each question,
the keyword rule's lane and the router's own lane, the `[rules]` modes of the lane policy, and for a line
of backend `md`, which Decision-1.1 answered, its reply under `md`, `state_sha256`, `state_facts`, `state_trimmed`
and `typed_fact_in_state`), the sha256 of the ontology built at the
base (none for backend `rule`, which builds nothing) and the directory digest of the untracked
`.ontofactory/upstream/` snapshot (`upstream_sha256`). A snapshot that holds a link is refused before
any route line: the digest counts regular files only, and the mission gate's copy of the snapshot fails
on a link that points nowhere. A router lane below the keyword
rule's is a `router-downgrade` decision line right after the route line (`acted` true only in block
mode, no line when off, the router's lane as its verdict); a plan_test or implement_test agent's
`RESULT: needs proof lane` is an `agent-escalation` decision line (`acted` true, verdict proof, the
reply under `result`) right after that agent's line, which records its `RESULT` line too, and before
the `lane:proof` label; R-MONEY or R-ACCESS acting in the test lane is a `check-escalation` decision
line (`acted` true, verdict proof, the rules under `checks`, the base and head they read) before the
`lane:proof` label, and plan starts again in the proof lane, so its decision cards reach the pushed
head; a person's no on card D0 is a human `lane` line before the `lane:test` label, and its commit
removes `contracts.py` and `checks.json`, since decide froze nothing. Verify ends with `ontofactory check`
(lifecycle/check.py) on base..verified head: a decision line per rule that `[rules]` does not turn off,
with the base, the head, the rule version, the item's lane, the rule's mode, its findings and the
digests of the code graph and the ontology it read, `acted` true exactly when a block-mode rule fired;
then an `ontofactory/check` status on the head, success unless a line acted, naming what fired. A
block-mode rule that fires fails verify and hands the fix agent its findings each time it fires, until
it stops or `max_fix_attempts` run out, so no head with a failing `ontofactory/check` status is pushed;
shadow, the default, acts on nothing. With `[tests] trusted_command` set, a run at the base needs
`[tests] reset_command`, or verify fails on the configuration. Verify's other decisions are lines too, `acted` true and with no head, so each goes on
the commit the item's last line went on: a `fail-to-pass` line each time the tests pass (the base, the
tested commit, each test run with its outcome at the head and the base, and the test it names), and a
`frozen-check` line for each change to a frozen check it judges (the path, the frozen and current
digests, the assertion floor and the reviewer's `RESULT` line, after the reviewer's agent line). The runner routes exactly as replay
recomputes the line (`replay.route_at`): at the base the line names, over the issue text and the
`[router]` config and `[rules]` modes of the base's tree, never the working tree, with the local model
trained in the process (`policy.fresh_model`), never the user-level model cache, and with the routing
hits and, for Decision-1.1, the routing state of the ontology `route_at` builds there (no second build). Once a route line recorded a
snapshot digest, no item routes against another snapshot, and an agent stage that changes the
snapshot fails. Agent lines carry the four token counts and `cost_usd` of the call's last accounting record,
the model ids and the Claude Code version its events report, the raw events kept under `factory-runs/events/`
as they arrived with their sha256, the reply's `RESULT` line, and digests of
the prompt templates and of the brief and impact text the agent got (empty unless `[rules] brief-impact` is in
block mode, the default; the check reviewer gets the brief too). A call that is not counted (`metrics.counted`:
no accounting record with all four counts, a cost and raw events) is a failed, unmetered call with its error,
and it stops the run as systemic, as does a call whose events hold a credential shape (each JSON escape of a line
break or tab read as a space, so a token at the start of a line is seen) or during which `.git/config` or
`.git/hooks/` changed; nothing a call that stops the run changed is committed, a fix attempt included. Agent-written
code also runs outside agent calls (prove, the test runs, deploy and smoke), so `.git/config` and `.git/hooks/` must
stay as `run()` found them: a change seen before a call refuses it, and one seen when a stage ends fails that stage,
both as systemic; the runner's own git writes neither (no `push -u`, `checkout --no-track`). A counted call that
stopped badly after its record keeps its counts and its error under `detail`, and `survivors` names what the engine
killed or found still running after the call. The log, its
anchor mark (`attempts.anchored`) and the events stay out of commits. `pr_checks_wait` ignores
`ontofactory/` and `mission-gate/` statuses, waits for an Actions check run and for the PR head to
be the head of the item's last push line, which is the head the ci line names; a wait that times out
leaves the ci stage waiting with no ci line. An item that merged ends `delivered` even when deploy
or smoke fails after the merge.

`ontofactory replay --repo R --record LOG --item ID --at COMMIT`, run from a checkout of COMMIT,
recomputes the item's decision lines that COMMIT wrote and prints `<seq> match` or `<seq> MISMATCH
<detail>` per line; it exits 0 only when every line matches. Its inputs are the line itself (the issue
text and labels the router read, the base and head), git objects in R, read with `git archive` into a
temporary directory, and R's untracked `.ontofactory/upstream/` snapshot, read in place. It never
consults GitHub, leaves R's working tree as it was, and reads the config of the line's commit, never
the working tree's. A route line is recomputed with `route_at`, as the runner decided it, under the
thresholds and `[rules]` modes of the base's config, and matches when the lane, its `lane_source` and the
probabilities to 4 decimals agree and so do the snapshot digest (compared first, so a changed snapshot is
named as the cause), the thresholds, the modes, the training digest, FEATURE_VERSION, the question
wording's digest, the rule version, the typed-fact lane and the hits that made it proof; a line of
backend `md` is recomputed from the Decision-1.1 reply it records, never by calling the service: the
reply must name no error, the snapshot digest and then the routing state rebuilt at its base must have
the line's `upstream_sha256` and `state_sha256`, the reply then goes through the same policy, and who
answered each question must match too, so a line whose reply was changed is a MISMATCH; a line of
backend `rule` is recomputed from its issue text alone.
The ontology digest is recorded, not compared, so a byte difference that changes no
concept hit (a build warning that names the checkout's path, say) cannot fail a matching decision. Under
`--ontology` with an empty ontology the typed-fact rule finds no hit, so a route line it set comes back
with the lane the rest of the policy gives (check 4's credit for the ontology layer). A
router-downgrade line matches when the route line before it, recomputed (a line of backend `md` under the
same checks, so a downgrade line is never recomputed from a reply that answered another state), has the
same router lane below the keyword rule's, the same rule version and the same `acted` (block mode in the base's config); an
agent-escalation line matches when the item is in the test lane and the agent line just before it is the
named agent's call, whose recorded `RESULT` line is `RESULT: needs proof lane`; a check-escalation line
matches when each rule it names fires on the base and head it names, recomputed in the test lane, and
under `--graph` or `--ontology` it answers the lane those inputs give (proof, or test). A check line is
recomputed with `ontofactory check` on the base and head it names, in the lane the item's earlier lines
set (a route line, an escalation, a person's lane line), and matches when the verdict and `rule_version`
agree; on an empty diff only R-GUARD
can fire. A fail-to-pass line matches when the tests it ran are the first of the tests base..commit adds
or changes, it stopped at the first that failed on the base or ran them all, and its verdict and named
test follow from the outcomes it records; replay runs no test. A frozen-check line matches when the
manifest, the check and its frozen version at its commit give its digests and floor, and its verdict
follows from the floor and the reviewer reply it records. A line from the `md` backend and any other rule is a MISMATCH. `--lean` prints `<seq> <verdict>` of the lean factory instead:
`policy.keyword_lane` for a route line, `pass` for a check line and `none` for any other rule.
`--graph FILE` and `--ontology FILE` recompute with those files in place of the code graph or the
ontology replay builds and print `<seq> <verdict> graph=<sha256> ontology=<sha256>`, the digests of the
files used (`none` when there is no code graph), or `<seq> ERROR <reason>` with exit 1 for a line they
cannot recompute. Replay builds the code graph with pyast, never graphify, and writes code-graph refs
relative to the graph root, so one commit's ontology saves to the same bytes in any checkout.

## Sandbox contract (larkspur-erp)

`.ontofactory/config.toml` names: the app package (`larkspur`), DocType metadata sources (app source
plus ERPNext source extracted from the pinned image), the deploy command (`bash sandbox/deploy.sh`),
the smoke command (`python tests/smoke/run.py`), and the approver name for the sandbox
(`sandbox-operator (simulated Larkspur approver)`). Approvals in the sandbox are simulated and say so
in every artifact.

## Measurement

Per item: lead time, stage durations, agent tokens, models and cost, failed agent
calls (no accounting record: a refusal, a start failure or a call cut off before its first record; counted,
never added as zero usage), routing probabilities and abstentions, clauses proved / checked / trusted / uncovered,
mutation score, CI duration and result, deploy result, smoke result, incidents within the run that
suspect the item's PR (change failure). The no-ontology control for the brief (random concepts at the
same token budget) is a planned experiment, recorded as not run until it runs.

Escaped defects are defects found in code after it merged (`metrics.escaped_defects`): incidents and
follow-up issues that name a merged item's PR, and review findings on a merged PR once confirmed, each
counted once per PR. A finding on a PR that never merged was caught before merge, so it is no escape.
`metrics` counts what the run record holds, the suspects of its own incident and follow-up items; a
caller that collects follow-up issues and confirmed review findings elsewhere passes them in.

Rework (fix attempts, receipts, pushed heads and CI rounds) is counted from the factory log, never
from lifecycle.json: a restart drops the restarted stage and every later record, and `fix_attempts`
holds only the last verify loop's count. The items that ran before the log existed were counted from
git and GitHub in `../experiments/rework-1/rework-1.json`: factory/LFS-1 has 4 fix-attempt commits
and 4 CI rounds, 3 of them failed, where lifecycle.json records 1 fix attempt and one ci stage, and
factory/LFS-3 has 4 fix-attempt commits and 3 CI rounds, 2 of them failed, where it records 0 fix
attempts and one ci stage.
