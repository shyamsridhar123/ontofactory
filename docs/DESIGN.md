# ontofactory design

This document describes how ontofactory works inside, at lane policy rule version 7. The README covers usage and configuration. [EVIDENCE.md](EVIDENCE.md) holds the measurements behind the choices below, and [HISTORY.md](HISTORY.md) holds the designs they replaced.

Scope: a software factory that combines an AST code graph, a lifecycle ontology and a decision-model router, with Proof-Driven Development (PDD) gates taken from GitHub Next's PDD Kit. Test bed: the fictitious Larkspur Field Supply Co. on ERPNext v16.61.0 (repository `larkspur-erp`).

## Design rules

Each rule comes from a measurement or a failure. [EVIDENCE.md](EVIDENCE.md#design-constraints) gives the source of each.

1. Route once per work item, at a stage boundary, and store the decision. Per-turn routing made changes nobody needed.
2. The ontology must reach the prompts, feed routing and impact analysis, and be measured against a control without it. A green test suite does not show that it did.
3. Metadata alone misses policy concepts such as an approval threshold, so requirements and decision cards enter the ontology too.
4. Attach the impact text to the planning, implement, over-promise review and fix prompts, nearest first, within 400 tokens. A router question about loading the code graph was undecided on every real item.
5. Pin graphify 0.9.91 or later in the factory's own environment, and never upgrade the user's global install.
6. Record outcome metrics for every item: stage timings, routing confidence, verification coverage, mutation score, CI, deploy and smoke results, and incidents after deploy.

## PDD Kit mapping

PDD Kit (GitHub Next and Microsoft Research, a research prototype, November 2026) has no public package. It runs inside Chopin and proves Rust with Verus. ERPNext is Python, so the factory keeps PDD's artifacts and gates and swaps the prover.

| PDD Kit element | ontofactory element |
| --- | --- |
| Plain-language requirements | `WorkItem` from a GitHub issue; requirements R1 to Rn in `intent.md` |
| Decision cards | `specs/<id>/decision-cards.md`; the run stops until each card has an answer and an approver |
| Intent artifact | `specs/<id>/intent.md`: requirements in the user's words, and an intent map from each requirement to clauses |
| Spec landscape (proved against trusted) | `ontofactory plan` prints it; `ontofactory receipt` fills it with evidence |
| Formal spec (`requires`, `ensures`) | `specs/<id>/contracts.py`: executable clauses over inputs and result |
| Trusted boundary with assumed contract | `Trusted(...)` entries, each paired with a named test |
| Verus check | An exhaustive check over finite domains (a proof for deterministic pure code), or a CrossHair search when installed. `--method verus` reports unavailable, because every target is a Python function. |
| LLM verifier for uncovered requirements | `prove` lists requirements with neither a proved clause nor a passing test |
| Mutation check per `ensures` clause | AST mutants of the target; every clause must kill at least one mutant |
| PR as receipt | The `## Receipt` section of the pull request body, with proved, checked and trusted labels |
| CI runs the check | larkspur-erp's `factory-verify` workflow runs `ontofactory prove --ci --no-trusted-run`; the `Server` job in `ci.yml` runs the trusted-boundary tests on a real site |

The labels mean exactly this. Proved: every input in a declared finite domain was checked. Checked: a property-based or symbolic search found no counterexample; this is not a proof. Trusted: an assumed contract at a boundary the factory does not verify, paired with a test. Uncovered: no evidence. A green receipt on a wrong spec is worse than no receipt, so decision cards come first.

## Package layout

Python 3.11 or later. The core runtime has no third-party dependency.

```
src/ontofactory/
  cli.py              argparse entry: index | ontology | route | plan | prove | receipt | brief | run | metrics | replay | check
  config.py           load <repo>/.ontofactory/config.toml (tomllib) into a Config dataclass
  pyast.py            stdlib ast facts for Python files
  ast_index.py        code graph: graphify adapter (subprocess, optional) with a pyast fallback
  ontology/
    schema.py         classes, relations, allowed (class, relation, class) triples, required props
    store.py          Ontology graph: nodes and edges, provenance, status, validate(), load and save JSON
    frappe.py         Frappe DocType JSON and hooks.py to domain concepts and mappings
    build.py          metadata + code graph + specs to ontology; the confirm-or-drop rule
    query.py          concepts_for_text, impact(symbol), trace(requirement), neighbors
    brief.py          a brief of at most N tokens for an agent prompt
  router/
    contract.py       typed questions (choice, noul), answers with probabilities, thresholds, abstention
    features.py       text features and the keyword rule's word lists
    local.py          stdlib multinomial logistic regression with temperature scaling; train, predict, save
    md1.py            Microsoft Decision-1.1 systemone backend (Entra through the az CLI, or an api-key)
    state.py          routing_hits (the concept matcher) and routing_state (Decision-1.1's state)
    policy.py         the three questions, the lane policy, thresholds; route(work_item, hits, onto=) -> RoutingDecision
    eval.py           accuracy, macro-F1, ECE and abstain rate on a held-out file; replay of a lane policy
                      with unsafe misses (Wilson 95%), human stops and exact McNemar pairs
    data/             routing_train.jsonl, routing_heldout.jsonl
  pdd/
    spec.py           DSL: Spec, requires, ensures, finite domains, Trusted, relational clauses
    verify.py         exhaustive | property (hypothesis, optional) | symbolic (crosshair, optional) | verus (optional)
    mutate.py         AST mutation operators, per-clause kill matrix, equivalent-mutant detection on finite domains
    landscape.py      requirement to evidence status table
    receipt.py        Markdown receipt for the PR body; JSON receipt for the ontology
    intent.py         intent.md and decision-cards.md parsing and validation
  engine/
    claude.py         headless Claude Code adapter (`claude -p`, stream-json events) on Microsoft Foundry
    github.py         gh wrapper: issue view, comment and label; pr create, view, checks and merge; commit statuses
    prompts/          plan.md, plan_test.md, plan_checks.md, review_intent.md, review_overpromise.md,
                      implement.md, implement_test.md, fix.md, review_check.md
  lifecycle/
    model.py          WorkItem, Stage, Run records; the lifecycle.json schema
    runner.py         stage machine and resume
    attempts.py       the factory log: hash-chained factory-runs/attempts.jsonl
    replay.py         `ontofactory replay`: recompute logged decisions from the record and git objects
    check.py          `ontofactory check`: the seven rules verify runs on base..verified head
    integrity.py      test integrity, the tests a branch adds or changes, and the checks frozen with a spec
    metrics.py        per-item and per-run metrics, escaped defects
tests/                pytest; no network; engine and gh mocked
```

The optional extra `verify` adds hypothesis. CrossHair and graphify (0.9.91 or later, checked at run time) are found through `[tools]` in the config, then this checkout's gitignored `.tools/` folder, then PATH. The user's global tool installs are never touched.

## Ontology

`ontology/schema.py` and `ontology/store.py`.

Node: `{"id": str, "cls": str, "label": str, "props": dict, "prov": {"source": str, "ref": str}, "status": "proposed"|"confirmed"|"certified"|"ambiguous", "confidence": float}`

Edge: `{"src": str, "rel": str, "dst": str, "prov": {...}, "status": ..., "confidence": float}`

Classes: `DocType, Field, Role, Module, Symbol, DocEvent, WorkItem, Requirement, DecisionCard, Contract, Trusted, Test, Verification, Mutant, Receipt, RoutingDecision, PullRequest, Deployment, Incident`.

Allowed triples. Anything else fails `validate()`.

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

Ids are `cls:key`, for example `DocType:Sales Order`, `Field:Sales Order.additional_discount_percentage`, `Symbol:larkspur.policy.discount.required_approval`, `Requirement:LFS-1.R2` and `Contract:LFS-1.C3`. Frappe core extracted to `.ontofactory/upstream/frappe-core` gets symbol ids under `frappe-core.`, because a config path cannot name its package.

Field props: `doctype`, `fieldname`, `fieldtype`, `options` when set, `custom` for a custom field, and each of `no_copy`, `allow_on_submit`, `reqd`, `read_only`, `permlevel`, `set_only_once`, `fetch_from`, `default` and `unique` that the definition states. An explicit 0 is kept, so a rule can tell a stated 0 from a default. Custom fields come from `fixtures/custom_field.json` and from literal `create_custom_fields` calls under `code_paths`; a call whose fields are computed in code is skipped with a warning. `readsField` and `writesField` come from attribute access (and `get`, `set`, `db_set` and `append` with a literal name) on a hook handler's doc, on the child rows it loops over, and in the module functions either is passed to. An access is kept only when the DocType has the field.

Status rule. An edge that an LLM or a name match proposes starts as `proposed`. `build.py` promotes it to `confirmed` only when a deterministic check passes: the field exists in DocType metadata, the handler resolves to a symbol in the AST, or the test exists and ran. It drops proposed edges that fail. `certified` needs a recorded human approver. graphify labels map EXTRACTED to confirmed, INFERRED to proposed and AMBIGUOUS to ambiguous. Impact analysis follows confirmed calls only. `ontology build` also reads each spec's `receipt.json` and confirms the contracts and trusted entries it shows proved, checked or passed, while the spec still has the hash the receipt was written for.

`Ontology` API: `add_node(...)`, `add_edge(...)`, `get(id)`, `out(id, rel=None)`, `inn(id, rel=None)`, `validate() -> list[str]`, `save(path)`, `load(path)`, `stats() -> dict`, `merge(other)`.

`query.py`: `concepts_for_text(onto, text, whole=False) -> list[(node_id, score)]` matches labels, field names and synonyms, with case and plural folding. `whole=True` keeps the hits whose whole name the text says (see routing hits below). `impact(onto, symbol_id, depth=3) -> dict` gives callers, DocTypes, requirements, contracts and tests. `trace(onto, requirement_id) -> dict`.

`brief.py`: `brief(onto, work_item_text, max_tokens=400) -> str`, with tokens estimated as characters / 4. Sections in priority order: DocTypes, Fields, Roles, Handlers, Contracts, Tests, Requirements. Lines are taken round-robin, so a tight budget still shows a little of each section.

Every agent prompt gets the brief. A prompt with no slot for it, such as `fix.md` and `review_check.md`, gets it appended as a section of its own. The impact text lists the code-graph and ontology neighbours of the matched concepts, ordered by hop count and cut to 400 tokens. It goes to the plan, plan_test, plan_checks, implement, implement_test, over-promise review and fix prompts. The intent reviewer and the check reviewer do not get it. `[rules] brief-impact` in `shadow` or `off` gives agents neither.

## Router

`router/contract.py`, `router/state.py` and `router/policy.py`.

```python
Question(name, type: "choice"|"noul", instructions, criteria: dict[str, str])
Answer(name, choice: str|None, probabilities: dict[str, float], p_yes: float|None, decided: bool, backend: str)
RoutingDecision(work_item_id, answers: dict[str, Answer], lane, work_type, load_graph: bool, abstained: bool,
                reasons: list[str], provenance: dict, lane_source: str|None, router_lane: str|None,
                keyword_lane: str|None)
```

Questions, asked once per work item:

- `work_type`, a choice: feature, bug, incident, question, chore.
- `lane`, a choice: proof (money, approvals, pricing, permissions logic), test (an ordinary change), human (a person must decide: policy, ambiguity, no code).
- `touches_money_or_access`, a yes or no question (noul).

`load_graph` is always true: no router question decides whether agents get the impact text.

### Lane policy

Thresholds come from `[router]`. A choice is decided when its top probability is at least 0.70. A noul answer is yes at 0.80 or more, no at 0.20 or less, and undecided in between.

`policy.decide` gives the router's lane:

1. An undecided `lane` whose top answer is human abstains to `human`.
2. Any other undecided `lane`, or an undecided `touches_money_or_access`, abstains to `proof`. When that abstention sets the live lane (`lane_source` abstention), plan adds card D0, "Does this change alter money or access logic?" A person's no at decide moves the item to `test`.
3. `touches_money_or_access` yes with `lane` test escalates to `proof`.

The live lane is the strictest (test, then proof, then human) of the router's lane and `policy.keyword_lane`, the lean factory's rule. The keyword rule reads the router's own word lists and no model or ontology: human for a title phrased as a question, proof when the money or access words match, test otherwise. A tie goes to the keyword rule, since the lean factory has that lane too.

`[rules]` decides which part acts:

- A router lane above the keyword lane acts while `router-escalation` is in block mode (the default). For an abstention the rule is `strictest-path-abstention`, also block by default.
- A router lane below the keyword lane is a router downgrade. It is logged in shadow by default and acts only in block mode.
- In shadow or off, the keyword lane stands, and the route line still records the router's lane.

`lane_source` names the part that set the lane: `keyword`, `router` or `abstention`. `RULE_VERSION` is 7. Bump it whenever `route()` or `decide()` changes how answers become a lane.

Two more paths move an item to proof after route. A plan_test or implement_test agent's `RESULT: needs proof lane` moves it, and so do R-MONEY and R-ACCESS acting in the test lane.

The router ignores `lane:` and `type:` labels on the issue. Route posts its own answers there, and routing the issue again must not read them back.

### Routing hits

`state.routing_hits` is `concepts_for_text(..., whole=True)` less Frappe's automatic and catch-all roles (All, Guest, Desk User, Employee), which a text names for reasons of its own ("all three teams"). A node counts only when the text says its whole name:

- Every word of the name is in the text.
- For a multi-word DocType or Role, the words are in order and side by side, stopwords aside. So "Sales" in a signature line and "order about 400 packs" do not name Sales Order.
- A Field counts only on the DocType the text names best of those it names whole. A field never brings in a DocType the text does not name: "Make the ops dashboard better" names no DocType, so Vehicle.make and User.dashboard are no hits.

A fixed score cannot be the floor, because a score falls as its text grows. [EVIDENCE.md](EVIDENCE.md#routing-hits-and-the-routing-state) has the figures.

The routing hits set no lane. They pick the DocTypes for Decision-1.1's state, and the route line records them.

### Routing state

`state.routing_state(work_item, onto)` is `{"item": {id, title, body, labels}, "facts": [...]}`. It holds one fact per DocType that a routing hit names (a DocType hit, or the DocType of a Field hit), in the order of the hits. A longer, rarer name scores higher, so trimming drops a fact named by one common word before one named by a phrase. A fact holds:

- `doctype`;
- `handlers`: one per DocEvent handler from the ontology's `handles` and `on` edges, with its `events` and its confirmed code-graph `calls`. Callees that contracts constrain, or that read or write a field, come first, then other app code, then framework code;
- `money_fields`: its Currency and Percent fields with `field`, `label` and `fieldtype`, plus those of other DocTypes (a child table's, named `DocType.field`) that the handlers or their callees read or write. Touched fields come first, with `read_by` and `written_by`. A `base_` field that mirrors another in the company's currency comes last;
- `roles`: each role with `canRead`, `canWrite` or `canSubmit` on it, and its `permissions`;
- `contracts`: the first 10 that constrain a handler or a callee.

A DocType that holds no money and runs no handler gets a fact only when a role the text names may read, write or submit it. "Restrict write access on Price List to the Sales Manager role" keeps Price List. A one-word name in an everyday phrase still gets a fact when its DocType has a handler or a money field: "the user guide" names User.

The state is deterministic, JSON-serializable and at most 8,000 characters of canonical JSON (`sort_keys`, separators `,` and `:`, `ensure_ascii` false). When it is longer, `_fit` trims in this order:

1. the end of the body, down to 2,000 characters;
2. one entry at a time from the end of the longest list, by kind: money fields, then contracts, roles, calls and handlers;
3. whole facts, from the last;
4. the rest of the body.

`trimmed` counts what went, by kind (the body in characters).

### Backends

- `md1`, or `auto` when `ONTOFACTORY_DECISION_ENDPOINT` is set: Microsoft Decision-1.1. `md1.py` posts to the `systemone` route with `model` set to `ONTOFACTORY_DECISION_DEPLOYMENT`. The token comes from `az account get-access-token --resource https://cognitiveservices.azure.com`, with `--tenant` from `ONTOFACTORY_DECISION_TENANT` when that is set; `ONTOFACTORY_DECISION_API_KEY` replaces the token with an `api-key` header. The endpoint must be https, and a redirect is a failure, so the credential goes nowhere else. Errors name only the exception type, the HTTP status and the service's own error code; the credential never reaches a log or a message. Decision-1.1 answers the three questions from the routing state, sent as a JSON object (Microsoft Learn: the state can be text or JSON). Each question it answers usably is decided from its probabilities with the thresholds (answer backend `md1`). A question it leaves unusable falls back to the local model (backend `local`), with a reason line. A reply whose error is set, or that answers no question usably, raises `Md1Error`: the route stage fails and no other model sets the lane. `md1` with no endpoint raises `ValueError`.
- `local`: the local model, trained on `data/routing_train.jsonl` with word n-gram features of the issue text. It answers every question under backend `local`. The factory trains it in its own process (`policy.fresh_model`), so no cached file outside the checkout decides a logged lane.
- `rule`: the lean factory's router, `policy.keyword_route`. Every answer is the keyword rule's, with no model, no ontology and no service.

The provenance of a Decision-1.1 route keeps the reply under `md`: its answers (probabilities per question, keyed yes and no for a noul question), each choice answer's confidence, and the model the reply names. The request keys a noul question's criteria true and false, as Decision-1.1 expects. The provenance also keeps `state_sha256` (the sha256 of the state's canonical JSON), `state_facts` (the DocTypes of its facts) and `state_trimmed`. So a route line shows what Decision-1.1 had without a rebuild.

## PDD

`pdd/spec.py`:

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

`verify(spec, method="auto") -> SpecResult`, with a `ClauseResult(clause, status: proved|checked|refuted|error|unavailable, method, inputs_checked, counterexample)` per clause. `auto` is exhaustive when the product of the finite domains is at most 2,000,000, else property (hypothesis) when installed, else random sampling labelled `checked (sampled)`. Each input runs twice, and a target that answers differently is an error, because "proved" assumes a deterministic, pure function. `verus` reports unavailable: Verus proves Rust, and every target is a Python function.

`mutation_check(spec) -> MutationReport(mutants, killed, equivalent, survived, per_clause_kills, vacuous_clauses)`. Operators: comparison swap, boundary shift (+/-1 on int constants), boolean and/or swap, unary not removal, return-value swap among returned names, branch deletion. On fully finite domains, a mutant whose outputs equal the original's everywhere is `equivalent`, not a spec gap.

`receipt(spec_result, mutation_report, trusted_results, requirements) -> (markdown, json)`. A requirement takes the weakest status of its evidence: refuted, uncovered, trusted, checked, proved. A clause or trusted id without a result counts as uncovered.

The proof runs in a separate `python -I` process whose working folder is the system temp folder, so no file in the repository can stand in for ontofactory or the standard library at startup.

## Engine

`ClaudeEngine(command, model, max_turns).run(prompt, cwd, allowed_tools, max_turns=, timeout=) -> EngineResult` runs Claude Code 2.1.295, the build whose sha256 `engine/claude.py` pins, on the Microsoft Foundry deployment that `model` names. The argv and child environment are the ones recorded before mission gate version 2 froze (`scratch/engine-claude-design.md`, revision 4, in the workspace):

```
claude -p --output-format stream-json --verbose --permission-mode manual --permission-prompts none
       --max-turns N --restricted --safe-mode --strict-mcp-config --no-session-persistence
       --settings '{"permissions":{"blockReadsOutsideWorkingDirectories":true}}'
       --tools <names> --allowedTools <rules> --disallowedTools "Bash(git:*),Bash(gh:*),Bash(docker:*),Bash(curl:*),Bash(wget:*)"
       --max-budget-usd 10 --model <deployment>
```

The prompt goes on stdin, never in argv: Windows caps a command line at 32,767 characters, and the prompt holds issue text. Each call gets a fresh `CLAUDE_CONFIG_DIR`. The child environment is an allowlist plus `CLAUDE_CODE_USE_FOUNDRY=1`, `ANTHROPIC_FOUNDRY_RESOURCE` and `AZURE_TOKEN_CREDENTIALS=dev`, so Claude Code signs in through the operator's az login and no key.

A call starts nothing, and returns `ok` false with no events, when:

- a key, token, gateway or other host variable is set;
- the resource (`foundry_resource`, else `ANTHROPIC_FOUNDRY_RESOURCE`) is missing or is not a bare resource name;
- there is no tenant to check az against (`azure_tenant`, else `ONTOFACTORY_ENGINE_TENANT`), or az's default account is in another tenant;
- the binary's sha256 differs from the pinned build's;
- managed settings would reach the call;
- a process that an earlier call left, in this process or an earlier one, still runs, or cannot be checked because the process list cannot be read.

A `.cmd` or `.bat` shim is refused, because cmd.exe would parse the arguments.

`parse_stream` reads stdout as mission gate version 2's `claude_events` does, split on LF only: the CLI version from the init event, the model ids from the assistant events and every `modelUsage` key, and the four token counts and `total_cost_usd` of the last accounting record. The prompt is written from a thread of its own, and stdout and stderr are read as they arrive, so the time limit holds while Windows writes stdin. On the time limit the process tree is killed and the partial stdout kept. Processes started during the call whose command line names its folder are killed after it. Any that outlive the kill refuse later calls until a process list shows them gone.

`GitHub` wraps `gh` with JSON output. Every call is logged to `factory-runs/<item>.gh.jsonl`.

## Lifecycle

### Stage machine

Stages run in order: `intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy, smoke`. Incidents add `observe` before `intake` and record `suspects`, the pull request the incident points to. Each stage records its start, finish and evidence. A stage passes or is skipped, waits for a person (decide, approve), or fails. Waiting or failing stops the run, and the next `run()` starts again at that stage. Human-lane items stop after route, with a comment on the issue.

Proof-lane plan writes `intent.md`, `decision-cards.md`, `contracts.py` and `build-plan.md` through three agent calls (planner, intent reviewer, over-promise reviewer), then a fourth call (`plan_checks.md`) writes the trusted-boundary tests and smoke scenarios the spec names. Test-lane plan writes `intent.md` and `build-plan.md`. Decide waits for every card, then writes the spec hash to `approved.sha256`; `prove --ci` checks that the spec still has it.

Card D0. When the router's abstention to proof sets the live lane, plan adds card D0: "Does this change alter money or access logic?" (`Runner._abstained`: the item's last lane line is a route line with verdict proof and `lane_source` abstention.) When the keyword rule says proof too, the tie goes to the keyword rule and there is no D0, because a no could not lower the lane. An approver's no moves the item to the test lane. The runner then records a person's lane line, removes `contracts.py` and `checks.json` (decide froze nothing), and posts `lane:test`. The other cards then need no answer. A yes, or no answer yet, sends every card to validation.

Merge squash-merges at the verified head (`--match-head-commit`). Deploy checks out the default branch, pulls it and runs `[deploy] command`. An item that merged ends `delivered` even when deploy or smoke fails after the merge.

### Agent fences

Issue text reaches a prompt only as quoted data. After each agent run, the runner restores, and fails the stage on, any path that stage may not change:

- The planning agents may touch only `specs/<id>/`.
- Implement and fix may touch nothing under `specs/`, `.ontofactory/`, `.claude/`, `.github/`, `.gitattributes`, `.gitmodules`, the run record or `[project] protected_paths`, except to append a card to the item's own `decision-cards.md`.

Existing decision cards stay exactly as they were. Any answer or approver an agent writes on a new card is emptied before the commit, so only a person answers a card. The runner's own git calls never run repository hooks or fsmonitor.

A call that stops the run:

- a call that is not counted (`metrics.counted`: no accounting record with all four token counts, a cost and raw events), because a lost sign-in or network would fail every later call the same way;
- a call whose raw events hold a credential shape (each JSON escape of a line break or tab is read as a space, so a token at the start of a line is seen);
- a call during which `.git/config` or a file under `.git/hooks/` changed.

Each of these stops the run as systemic. No other agent call starts, nothing the call changed is committed (a fix attempt included), and the stage fails with evidence that starts `systemic:`. Agent-written code also runs outside agent calls, as the operator (prove, the test runs, deploy and smoke). So `.git/config` and `.git/hooks/` must stay as `run()` found them: a change seen before a call refuses the call, and one seen when a stage ends fails the stage, both as systemic. Once an item's calls cost the spend ceiling (60 USD of Claude Code's estimates), the next call is refused.

### Verification

Before every verification attempt (both lanes, including after each fix), `lifecycle/integrity.py` compares the item branch with its merge base on the default branch. It refuses the stage when a test file was deleted or moved, a `test_` function disappeared, or skip or expected-failure markers were added. Removing an obsolete test is a decision for a person.

A test that fails on the base. Once the tests pass, verify runs each test the branch adds or changes (`integrity.changed_tests`, read from git objects) on its own with `[tests] trusted_command`. It runs at the head and then at the base, with the branch's test-side files laid over the base, between two runs of `[tests] reset_command`, until one test fails at the base. The receipt names that test. Without one, verify fails the attempt and the fix agent is told to write one.

A test counts as failing on the base only when it ran and failed or errored, or when its module could not import the code it tests (`ImportError` or `ModuleNotFoundError` with no test summary). A run that never reached the test (the sandbox down, a skip, nothing collected) does not count. Base runs check out the base in the working tree, lay the branch's test-side files over it (test files, `conftest.py` and anything under a `tests` or `test` folder), and check the branch out again. They refuse a tree with uncommitted changes to tracked files. With `[tests] trusted_command` set, a run at the base needs `[tests] reset_command`, or verify fails on the configuration.

Checks frozen before code. In the proof lane, `specs/<id>/checks.json` holds the digests of the trusted-boundary tests and smoke scenarios that `plan_checks.md` wrote, and it sits inside the spec hash decide freezes. The checks agent may write those files and nothing else, and a check on a protected path or outside the repository fails plan before the agent runs. At each verify attempt, `integrity.frozen_check_edits` reads the manifest, each check and its frozen version from git objects at HEAD:

- A check that lost a function, lost an assertion (assert statements, `assert*`, `fail` and `raises` calls, `raise AssertionError`) or gained a skip marker is refused (`integrity.weaker`).
- Any other change goes to a reviewer agent (`review_check.md`) that reads both versions and can change nothing. Only `RESULT: same strength` accepts it.
- An accepted version is not reviewed again. A frozen check with uncommitted changes is refused before any review.

A refusal fails verify for a person to decide.

Requirements a card rewrote. `pdd.intent.rewrites` flags a requirement whose card a person answered with something other than the option the planner recommended, or with no option. The receipt lists them for the issue author, not the approver of record, to accept.

`ontofactory check` ends verify. `lifecycle/check.py` runs seven rules on base..verified head, read from git objects the way replay reads them. B1 and R-GUARD apply in the proof lane, R-MONEY and R-ACCESS in the test lane, and B2, B3 and R-COPY in both. Changed functions are the module-level functions and methods under `graph_paths`, outside test modules, whose AST (line numbers left out) differs from the base's. What a function calls comes from the code graph; which DocTypes are submittable, which flags a field states and which typed fields a function reads and writes come from the ontology. On an empty change only R-GUARD can fire. A rule in block mode that fires fails verify and hands the fix agent its findings each time it fires, until it stops or `max_fix_attempts` run out. So no head with a failing `ontofactory/check` status is pushed. R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane, and plan starts again there.

### lifecycle.json

The acceptance gate reads this file, so do not change field names.

```json
{"version": 1, "repo": "shyamsridhar123/larkspur-erp", "items": [
  {"id": "LFS-1", "type": "feature", "title": "...", "issue_url": "https://github.com/.../issues/1",
   "route": {"lane": "proof", "work_type": "feature", "load_graph": true, "abstained": false,
             "backend": "md1", "probabilities": {"lane": {"proof": 0.91, "test": 0.07, "human": 0.02}}},
   "stages": [{"name": "intake", "status": "passed", "started_at": "...", "finished_at": "...", "evidence": "..."}],
   "pr_url": "https://github.com/.../pull/3", "receipt": {"proved": 5, "checked": 1, "trusted": 2, "uncovered": 0},
   "metrics": {"lead_time_s": 0, "agent_cost_usd": 0, "mutation_score": 0.0}}]}
```

lifecycle.json keeps one record per stage and the fix attempts of the last verify loop. A restart drops the restarted stage and every later record.

### The factory log

`factory-runs/attempts.jsonl` keeps every attempt: one JSON line per stage attempt, route decision, agent call, human action (card answers, lane assignment, override, approval), push, CI round and end of an item, in the format that `gates/MISSION.md` fixes under "Factory log".

Chain and anchors:

- Each line carries `seq`, the sha256 of the line before it (`prev`, 64 zeros on line 1), the ontofactory commit that wrote it and the commit its status goes on: the route base until the item pushes, then the pushed head. Changing, dropping or reordering a line breaks the chain.
- The runner writes a line wherever it changes lifecycle.json. `attempts.append` refuses, before writing, any line the mission gate's log reader would refuse.
- Before the next stage starts, the runner posts each line's sha256 as an `ontofactory/log/<item>` commit status. A commit GitHub lacks goes to `refs/ontofactory/<item>/<sha>` first, and so does the commit of a fix line. A stage appends all of its agent lines before it posts their statuses, so a status GitHub refuses costs no line. The next run posts every missing status before its first stage.
- A runner pins the ontofactory commit it starts from. It refuses to start from a checkout with uncommitted changes, or one whose HEAD moved after the process imported the runner, and it stops appending once the checkout moves.
- It refuses to append to a log whose chain is broken, and it refuses an item that pushed to `factory/<item>` before it had a line, because GitHub keeps those pushes and the log cannot.

Route lines carry:

- the issue text as the router read it, and the probabilities;
- the router's provenance: training digest, feature and rule versions, thresholds, a digest of the question wording, labels, the routing hits of the ontology built at the base, who answered each question, the keyword rule's lane, the router's own lane, and the `[rules]` modes of the lane policy;
- for a line of backend `md`, which Decision-1.1 answered: its reply under `md`, `state_sha256`, `state_facts` and `state_trimmed`;
- the sha256 of the ontology built at the base (none for backend `rule`, which builds nothing), and the directory digest of the untracked `.ontofactory/upstream/` snapshot (`upstream_sha256`). Once a line recorded a snapshot digest, no item routes against another snapshot, and an agent stage that changes the snapshot fails. A snapshot that holds a link is refused before any route line.

The runner routes exactly as replay recomputes the line, with `replay.route_at`:

- at the base the line names, over the issue text;
- with the `[router]` config and `[rules]` modes of the base's tree, never the working tree's;
- with the local model trained in the process;
- with the routing hits and, for Decision-1.1, the routing state of the ontology that `route_at` builds there.

Decision lines:

| Line | Written when | Records |
| --- | --- | --- |
| `router-downgrade` | A router lane is below the keyword lane, right after the route line | `acted` true only in block mode; no line when off; the router's lane as the verdict |
| `agent-escalation` | A plan_test or implement_test agent replies `RESULT: needs proof lane` | `acted` true, verdict proof, the reply under `result`; it comes right after that agent's line and before the `lane:proof` label |
| `check-escalation` | R-MONEY or R-ACCESS acts in the test lane | `acted` true, verdict proof, the rules under `checks`, and the base and head they read; before the `lane:proof` label |
| a human `lane` line | A person answers no on card D0 | before the `lane:test` label; its commit removes `contracts.py` and `checks.json` |
| one line per check rule not turned off | Verify ends | the base, the verified head, the rule version, the lane, the rule's mode, its findings and the digests of the code graph and ontology it read; `acted` true exactly when a block-mode rule fired |
| `fail-to-pass` | The tests pass in verify | the base, the tested commit, each test run with its outcome at the head and the base, and the test it names |
| `frozen-check` | Verify judges a change to a frozen check | the path, the frozen and current digests, the assertion floor and the reviewer's `RESULT` line, after the reviewer's agent line |

After the check lines, the head gets an `ontofactory/check` status: success unless a line acted, naming what fired. Fail-to-pass and frozen-check lines name no head, so each goes on the commit the item's last line went on.

Agent lines carry:

- the four token counts and `cost_usd` of the call's last accounting record;
- the model ids and the Claude Code version its events report;
- the reply's `RESULT` line;
- digests of the prompt templates and of the brief and impact text the agent got.

The raw events go to `factory-runs/events/` as they arrived, with their sha256. A call that is not counted is a failed, unmetered call with its error. A counted call that stopped badly after its record keeps its counts and its error under `detail`. `survivors` names what the engine killed, or found still running, after the call.

Other rules:

- An item routed before the log began has no route line naming its issue, so it gets no lane label and no resume until it restarts from intake.
- Restarting a human-lane item from intake or route is a person sending it on, so an `override` human line comes before the new route. A re-route that would put a planned item in the human lane fails, because the log could never show a person's lane before that item's first plan.
- `run()` writes an item's end line when the last stage it ran failed or left nothing to run: `delivered` once merged, else `stopped`. `Runner.end` writes the end line of a run that ended outside `run()`: `stopped` for a cap or a stop rule, `infra` for an infrastructure failure. It refuses a merged item. The last end line of an item counts.
- `pr_checks_wait` ignores `ontofactory/` and `mission-gate/` statuses, waits for an Actions check run, and waits for the PR head to be the head of the item's last push line, which is the head the ci line names. A wait that times out leaves the ci stage waiting with no ci line.
- The log, its anchor mark (`attempts.anchored`) and the events stay out of commits.

### Replay

`ontofactory replay --repo R --record LOG --item ID --at COMMIT`, run from a checkout of COMMIT, recomputes the item's decision lines that COMMIT wrote. It prints `<seq> match` or `<seq> MISMATCH <detail>` per line and exits 0 only when every line matches.

Its inputs are the line itself (the issue text and labels the router read, the base and head), git objects in R, read with `git archive` into a temporary folder, and R's untracked `.ontofactory/upstream/` snapshot, read in place. It never consults GitHub, leaves R's working tree as it was, and reads the config of the line's commit, never the working tree's. Replay builds the code graph with pyast, never graphify, and writes code-graph refs relative to the graph root, so one commit's ontology saves to the same bytes in any checkout.

How each line is recomputed:

- Route line: with `route_at`, as the runner decided it, under the thresholds and `[rules]` modes of the base's config. It matches when the lane, its `lane_source` and the probabilities to 4 decimals agree. These must agree too: the snapshot digest (compared first, so a changed snapshot is named as the cause), the thresholds, the modes, the training digest, `FEATURE_VERSION`, the question wording's digest and the rule version. The ontology digest is recorded, not compared. No part of the lane policy reads the routing hits, so a line of backend `local` does not depend on the ontology; a line of backend `md` depends on it through the state, whose sha256 replay compares.
- Route line of backend `md`: from the Decision-1.1 reply it records, never by calling the service. The reply must name no error. The snapshot digest, and then the routing state rebuilt at its base, must have the line's `upstream_sha256` and `state_sha256`. The reply then goes through the same policy, and who answered each question must match too. So a line whose reply was changed is a MISMATCH.
- Route line of backend `rule`: from its issue text alone.
- Router-downgrade line: from the route line before it, recomputed under the same checks. It matches when that route line has the same router lane below the keyword lane, the same rule version and the same `acted` (block mode in the base's config).
- Agent-escalation line: matches when the item is in the test lane and the agent line just before it is the named agent's call, whose recorded `RESULT` line is `RESULT: needs proof lane`.
- Check-escalation line: matches when each rule it names fires on the base and head it names, recomputed in the test lane.
- Check line: recomputed with `ontofactory check` on the base and head it names, in the lane the item's earlier lines set. It matches when the verdict and `rule_version` agree.
- Fail-to-pass line: matches when three things hold. The tests it ran are the first of the tests that base..commit adds or changes. It stopped at the first test that failed on the base, or ran them all. Its verdict and named test follow from the outcomes it records. Replay runs no test.
- Frozen-check line: matches when the manifest, the check and its frozen version at its commit give its digests and floor, and its verdict follows from the floor and the reviewer reply it records.

Any other rule is a MISMATCH. `--lean` prints `<seq> <verdict>` of the lean factory instead: `policy.keyword_lane` for a route line, `pass` for a check line and `none` for any other rule. `--graph FILE` and `--ontology FILE` recompute with those files in place of the code graph or the ontology replay builds. They print `<seq> <verdict> graph=<sha256> ontology=<sha256>`, with the digests of the files used (`none` when there is no code graph), or `<seq> ERROR <reason>` with exit 1 for a line they cannot recompute. Under `--ontology` with an empty ontology, a route line of backend `local` keeps its lane, since no part of the lane policy reads the routing hits. A route line of backend `md` whose state held a fact is an ERROR, since the state rebuilt from that ontology is not the one its reply answered.

Lines of rule version 6 or earlier can have `lane_source` `typed-fact` and `typed_fact_*` keys. Replay answers them from a checkout of the commit that wrote them (`--at`).

## Sandbox contract (larkspur-erp)

`.ontofactory/config.toml` names:

- the app package, `larkspur`;
- the DocType metadata sources: the app source, plus ERPNext and Frappe core extracted from the pinned `frappe/erpnext:v16.61.0` image;
- the Decision-1.1 router, with `router-downgrade` in block mode;
- the Claude Code engine;
- the test commands: `bash sandbox/test-app.sh`, with `--drop` as the reset command;
- the deploy command, `bash sandbox/deploy.sh`, and the smoke command, `python tests/smoke/run.py`;
- the approver for the sandbox, `sandbox-operator (simulated Larkspur approver)`.

Approvals in the sandbox are simulated and say so in every artifact.

## Measurement

The factory records, per item:

- lead time and stage durations;
- agent tokens, models and cost;
- failed agent calls: no accounting record, such as a refusal, a start failure or a call cut off before its first record. They are counted, never added as zero usage;
- routing probabilities and abstentions;
- clauses proved, checked, trusted and uncovered, and the mutation score;
- CI duration and result, the deploy result and the smoke result;
- incidents within the run that suspect the item's pull request (change failure).

The no-ontology control for the brief (random concepts at the same token budget) is a planned experiment, recorded as not run until it runs.

Escaped defects are defects found in code after it merged (`metrics.escaped_defects`): incidents and follow-up issues that name a merged item's pull request, and review findings on a merged pull request once confirmed, each counted once per pull request. A finding on a pull request that never merged was caught before merge, so it is no escape. `metrics` counts what the run record holds, the suspects of its own incident and follow-up items. A caller that collects follow-up issues and confirmed review findings elsewhere passes them in.

Rework (fix attempts, receipts, pushed heads and CI rounds) is counted from the factory log, never from lifecycle.json, because a restart drops records and `fix_attempts` holds only the last verify loop's count.
