# ontofactory

ontofactory takes a GitHub issue through twelve stages (intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy, smoke). It keeps the latest record of each stage in `factory-runs/lifecycle.json` of the target repository, and every attempt as a line of the append-only factory log, `factory-runs/attempts.jsonl` (see "Factory log"). The planning, coding and fixing agents run headless in Claude Code, the binary `[engine] command` names, on a Microsoft Foundry deployment that the operator's az login signs in to. `gh` does every GitHub step.

Three parts shape what an item gets. An AST code graph of the repository (graphify 0.9.91 or later when it is installed, Python's `ast` module otherwise) supplies callers and imports, and they reach the agents only as prompt text: the plan, implement, over-promise review and fix prompts get an impact list built from the graph and the ontology, each list ordered by hop count from the matched concept and cut to a 400-token budget. At the end of verify, `ontofactory check` runs seven rules over the code graph, the ontology and the diff (see `check` under Commands); they run in shadow and decide nothing until `[rules]` puts one in block mode. A lifecycle ontology joins Frappe DocType metadata, hooks, code symbols, requirements and contracts; the plan, implement and review prompts get a short brief from it (fix.md has no slot for the brief, so the runner appends it to the fix prompt as a section of its own). A decision router asks three questions once per item (work type, lane, and whether the change can alter money or access), and the live lane is the strictest of its lane, a keyword rule's and the typed-fact rule's: test, then proof (money, approvals, pricing or permissions logic), then human. With `[router] backend = "md1"`, or `auto` with an endpoint set, Microsoft Decision-1.1 answers the questions from a JSON state built from the ontology at the route base: the issue, and for each DocType the issue text names whole (a multi-word name as a phrase), its DocEvent handlers and their calls in the code graph, its Currency and Percent fields and those of a child table the handlers read or write (those first), the roles that may read, write or submit it, and the contracts on the handlers' callees. A DocType with no handler and no money field is in the state only when the text names a role that may open it, and a one-word name in an everyday phrase ("the user guide" names User) still gets its facts. When the state passes 8000 characters, the body's tail goes first, down to 2000 characters, then fact entries, and the state counts what went under `trimmed`. The local model reads the issue text only (live ontology concepts did not beat placebo concepts for it in `../experiments/replay-1/replay-1.json`); it answers what Decision-1.1 leaves unusable, and every question under backend `local`. The typed-fact rule says proof when a Role, or a Currency or Percent field, is among the routing hits: the ontology concepts whose whole name the issue text says (a multi-word DocType or Role as a phrase, a field only on the DocType the text names best), less Frappe's catch-all roles (All, Guest, Desk User, Employee). On a lane Decision-1.1 answered it acts only on the hits its state does not hold.

Proof-lane items follow Proof-Driven Development as GitHub Next and Microsoft Research describe it for PDD Kit: a person answers decision cards before any code is written, the spec is executable, every ensures clause must kill a mutant, and the pull request carries the receipt. Test-lane items (ordinary changes) get a short plan and no decision cards; decide is skipped, verify runs the repository tests, and the receipt says that no proof was attempted. Proof-lane verify runs the repository tests as well as the proof, so the fix agent sees a regression outside the trusted tests.

Both lanes share three verification fixes. Verify needs a test that fails on the base and passes on the branch: it runs the tests the branch adds or changes one at a time, at the head and then at the base with the branch's test files laid over it, and the receipt names the first that fails there; without one, the fix agent is told to write one. In the proof lane, a separate agent call at plan writes the trusted-boundary tests and smoke scenarios the spec names, before anyone writes code, and `specs/<id>/checks.json` freezes their digests inside the spec hash decide records. A frozen check that changes later is refused when it loses a function or an assertion or gains a skip marker, and any other change needs a separate reviewer agent, which can change nothing, to answer that every assertion kept its strength. The receipt flags each requirement a decision card may have rewritten, for the issue author to accept.

When the router cannot tell (its lane answer is below the threshold and not human, or its money or access answer is), the item takes the proof lane and plan adds card D0, "Does this change alter money or access logic?"; a person's no at decide moves the item to the test lane, the other cards then need no answer, and the runner removes the item's `contracts.py`, so `prove --ci` skips it. When the typed-fact rule says proof too, a no could not lower the lane, so plan adds no D0. A plan_test agent that ends with `RESULT: needs proof lane` moves the item to the proof lane, which plans it at once. A router lane below the keyword rule's is logged as a router downgrade and acts on nothing.

The typed-fact rule joined the lane policy by the preregistered test in `../gates/MISSION.md` (phase 2, "Lane policy"): it joins if replay-1 shows it catching labelled-proof rows the keyword rule misses while sending under half the labelled test rows to proof. On replay-1's 60 held-out rows the keyword rule misses 4 of the 21 labelled-proof rows (heldout-008 and heldout-024 go to test, heldout-002 and heldout-032 to human); the typed-fact rule sends 2 of those 4, heldout-002 and heldout-008, to proof, and 7 of the 23 labelled test rows, under half. Its cost on today's policy: against the text-only lane (the keyword rule, the router, abstention and card D0, with no concepts) it raises heldout-012, 017, 021, 045 and 055 from test to proof, 3 labelled test rows and 2 labelled human, on hits such as the Maintenance User, HR Manager and System Manager roles and the Currency field Shipping Rule.shipping_amount. Its gain: the text-only lane sends none of the 60 rows labelled proof straight to test, but it keeps heldout-008 and heldout-024 in proof only by abstention, where a no on card D0 would move them to test. The rule holds heldout-008 in proof, with no D0 card. That catch rests on two Role nodes whose only terms are plain words, Role:All ("all three teams") and Role:Employee ("An employee in Facilities"); Role:All is also one of heldout-021's hits ("with all its tasks"). Those figures come from the old matcher (the top 10 concept hits, no floor); with the routing hits the rule says proof on 3 of the 60 rows, against 25, all of which the keyword rule already sends to proof, and it catches none of the four rows the keyword rule misses (docs/DESIGN.md, "Router"). The rule only raises a lane: a tie keeps the part that set it as `lane_source`, a tie with an abstention gets no card D0, it has no `[rules]` mode, and the lean factory (`[router] backend = "rule"`) never reads it.

The test bed is [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp), an ERPNext v16.61.0 sandbox for the fictitious Larkspur Field Supply Co. [docs/DESIGN.md](docs/DESIGN.md) has the design and the measurements behind it.

## Install

```bash
uv sync
uv run ontofactory --help
```

Python 3.11 or later. The runtime uses only the standard library. Optional tools are found through `[tools]` in the config, then this checkout's `.tools/` directory, then PATH; a missing tool is reported as unavailable and nothing is faked:

| Tool | Used for | Default location |
| --- | --- | --- |
| graphify >= 0.9.91 | code graph (`index`, `ontology build`) | `.tools/graphify/Scripts/graphify.exe` (`bin/graphify` off Windows) |
| CrossHair | `prove --method symbolic` | `.tools/verify/Scripts/crosshair.exe` (`bin/crosshair` off Windows) |
| hypothesis | property checks on domains too large to enumerate | the `verify` extra |
| `claude` 2.1.295, `az`, `gh` | the plan, implement and fix agents (Claude Code at the sha256 `engine/claude.py` pins, on Microsoft Foundry through az's sign-in); issues, pull requests and commit statuses | `[engine] command` for `claude`; `az` and `gh` on PATH, logged in |

graphify reads a temporary copy of the sources, writes only under `.ontofactory/cache/`, and runs with `GRAPHIFY_NO_AUTO_REFRESH=1`, so it never rewrites your global graphify skill files.

## Configuration

Each target repository has `.ontofactory/config.toml`. Every key has a default, and an unknown section or key is an error. The Larkspur sandbox uses:

```toml
[project]
app_package = "larkspur"
github = "shyamsridhar123/larkspur-erp"
default_branch = "main"

[ontology]
doctype_sources = ["larkspur", ".ontofactory/upstream/erpnext", ".ontofactory/upstream/frappe-core"]
modules = ["Selling", "Stock", "Setup", "Accounts", "Core", "Larkspur"]
code_paths = ["larkspur"]   # read with pyast for handlers, controllers, custom fields and spec targets
graph_paths = ["larkspur"]  # indexed into the code graph

[deploy]
command = "bash sandbox/deploy.sh"

[smoke]
command = "python tests/smoke/run.py"

[approval]
approver = "sandbox-operator (simulated Larkspur approver)"
```

Other sections: `[router]` (backend `auto`, `local`, `md1` or `rule`; `act_threshold` 0.70, `noul_yes` 0.80, `noul_no` 0.20), `[pdd]` (`specs_dir`, `max_fix_attempts`), `[engine]` (`command`: the path of the pinned Claude Code binary; `model`: the Foundry deployment, such as `claude-opus-5`; `max_turns`) and `[tools]` (`graphify`, `crosshair`; a relative path is relative to the repo root, a bare name is looked up on PATH). Backend `rule` is the lean factory's router: the keyword rule's lane, with no model, no ontology build and no decision service, so its route lines say backend `rule`.

`[rules]` gives a mode to each of the protocol's 11 rule ids (`gates/MISSION.md`, "Protocol block"): `block` acts on the rule, `shadow` only logs it, `off` drops it. For an `ontofactory check` rule, `shadow` is the default and logs what fired; `block` acts on a rule that fired: verify fails and the fix agent gets the findings, each time it fires, until it stops firing or `max_fix_attempts` run out, so no head whose `ontofactory/check` status is a failure is ever pushed (the design's soft mode; a hard mode, where merge also waits for a person, is not built); R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane instead; `off` writes no line. `router-escalation` and `strictest-path-abstention` (default `block`) let the router's lane, or its abstention to proof, raise the live lane above the keyword rule's; in `shadow` or `off` the keyword rule's lane stands and the route line still records the router's. `router-downgrade` (default `shadow`) logs a router lane below the keyword rule's on a line of its own, acts on it in `block` mode and writes no line when `off`. `brief-impact` (default `block`) gives agents the ontology brief and the impact text; in `shadow` or `off` they get neither. `[ontology] money_fields` lists, as `"DocType.fieldname"`, the fields R-MONEY treats as money besides every Currency and Percent field, for example `"Sales Order.additional_discount_percentage"`, a Float in ERPNext v16.61.0; R-MONEY matches them by field name in a changed function's own code.

```toml
[rules]
B2 = "block"
R-GUARD = "off"

[ontology]
money_fields = ["Sales Order.additional_discount_percentage"]
```

Five more keys decide where tests run and who may approve. In the Larkspur sandbox they would read:

```toml
[tests]
command = "bash sandbox/test-app.sh"                                   # repository tests, run by verify in both lanes
trusted_command = "bash sandbox/test-app.sh --module {module} --test {name}"  # one trusted-boundary test
reset_command = "bash sandbox/test-app.sh --drop"                      # a fresh test site around each run at the base

[approval]
card_approvers = ["sandbox-operator"]   # an "Approved by" line must start with one of these

[project]
protected_paths = ["sandbox/", "tests/smoke/run.py"]  # implement and fix may not change these
```

`trusted_command` gets the test id as `{test}`, the dotted module of its file as `{module}` and its last `::` part as `{name}`; with none of them the id is appended. Both commands default to this interpreter's pytest. Verify also runs each test the branch adds or changes with `trusted_command`, once at the head and once at the base. `reset_command` runs before the run at the base and again after it, so the base gets a fresh test site and the head never inherits one built for the base; it is empty by default. With `trusted_command` set, which runs tests in the repository's own environment, verify refuses a run at the base until `reset_command` is set too, because the base would reuse the site the head's run migrated. Larkspur's `sandbox/test-app.sh` has no `--drop` yet, so Larkspur needs that flag and the setting before verify can name a test that fails on the base.

Commit `config.toml` on the default branch before `ontofactory run`. The runner commits what each stage may change and nothing else: the planning agents may change only `specs/<id>/`, and implement and fix may change nothing under `specs/` (except appending a card to their own item's `decision-cards.md`), `.ontofactory/`, `.claude/`, `.github/`, `factory-runs/` or `protected_paths`. A stage that changes anything else fails, and the runner restores those paths. Commits always leave out `factory-runs/`, `.ontofactory/ontology.json`, `.ontofactory/cache/`, `.hypothesis/` and `.pytest_cache/`, and the runner's git never runs repository hooks. Deploy, smoke and test commands run without a shell, and `{item}` in them becomes the item id. On Windows a backslash stays a path separator; put quotes around an argument that holds spaces, such as `"C:\Program Files\Git\bin\bash.exe"`. A bare `bash` can resolve to WSL's `bash.exe`; give the full path to Git Bash if that happens.

## PDD Kit mapping

| PDD Kit | ontofactory |
| --- | --- |
| Plain-language requirements | the GitHub issue, then R1..Rn in `specs/<id>/intent.md` |
| Decision cards | `specs/<id>/decision-cards.md`; decide waits until every card has an answer and an approver |
| Intent artifact | `intent.md` with an intent map from each requirement to clause (C) and trusted (T) ids |
| Formal spec | `specs/<id>/contracts.py`: `Spec`, `requires`, `ensures`, `trusted` over finite domains |
| Trusted boundary | `spec.trusted(...)` naming the framework call, the assumption and the test that checks it |
| Verus check | exhaustive check of every declared input (proved); a CrossHair search when installed (checked); Verus reports unavailable, since every target is a Python function |
| Mutation check per ensures clause | AST mutants of the target; a clause that kills none is vacuous |
| Spec landscape | `ontofactory plan` prints it; `ontofactory receipt` fills it with evidence |
| PR as receipt | the `## Receipt` section of the pull request body |

## Commands

Every command takes `--repo` (default: the current directory). Exit codes: 0 done, 1 a check failed (prove problems, validation problems, a failed stage), 2 a usage or configuration error.

`index` builds the code graph of `graph_paths` and saves it to `.ontofactory/cache/code-graph.json`.

```bash
ontofactory index --repo ../larkspur-erp
```

`ontology build` builds the ontology (metadata, hooks, source, specs and the code graph) and saves `.ontofactory/ontology.json`; `ontology stats` and `ontology validate` read the saved file. A Field node keeps each of `no_copy`, `allow_on_submit`, `reqd`, `read_only`, `permlevel`, `set_only_once`, `fetch_from`, `default` and `unique` that the field's definition states, an explicit 0 included. Custom fields come from `fixtures/custom_field.json` and from the literal `create_custom_fields` calls in the `.py` files under `code_paths`; a call whose fields are computed in code is skipped with a warning, as Larkspur's four discount approval fields are. Field access is read on a hook handler's doc, on the rows it loops over (`for row in doc.items` puts `row.qty` on the child DocType) and in each module-level function it passes doc or a row to, and an access is kept only when the DocType has the field. At larkspur-erp's seed commit the build has 7,022 nodes, 9,843 edges, no validation problems and 48 dropped edges, against 23 before: the two edges it dropped for `Sales Order.custom_order_source` are kept, and 27 accesses that helpers make to fields the loaded metadata lacks are new drops, 26 in ERPNext's Italian e-invoicing and Contact or Lead code and one read of `Sales Order Item.batch_no` in Larkspur (`../experiments/ontology-fields-1/ontology-fields-1.json`).

```bash
ontofactory ontology build --repo ../larkspur-erp
```

`brief` prints the brief an agent prompt gets for a work item, at most `--max-tokens` (default 400, estimated as characters / 4).

```bash
ontofactory brief --repo ../larkspur-erp "Sales orders with big discounts need a manager to approve them"
```

`route` routes an issue text given on the command line as the factory would, and prints the lane, the part of the lane policy that set it, the probabilities and the routing hits (the ontology concepts whose whole name the text contains), which the typed-fact rule reads and whose DocTypes' facts Decision-1.1 reads under backend `md1` or `auto`. The concepts come from `.ontofactory/ontology.json`, or from an ontology built in memory when none is saved; `--ontology FILE` names a saved ontology to use instead, so given the ontology built at the route base it routes as the factory does. `--json` prints the full decision.

```bash
ontofactory route --repo ../larkspur-erp "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

`plan` runs intake, route and plan for an item, then prints its spec landscape and decision cards. It never runs decide. `--replan` runs the plan stage again after cards are answered.

```bash
ontofactory plan LFS-1 --issue 1 --repo ../larkspur-erp
```

`run` starts or resumes an item and stops when a stage waits for a person or fails; the `next:` line says why it waits. `--restart-from <stage>` reruns a stage and everything after it. `--incident TITLE --suspects <PR URL>` opens an incident issue and runs it. When the implement or fix agent finds that the contract cannot be met, it appends a decision card and the run goes back to wait at decide. `--approver-kind person|simulated|agent` and `--active-minutes` say who acted in the run (a `--lane` decision, the card answers decide accepts, or a restart that sends a human-lane item on) and for how long, for the factory log; without them a sandbox with an `[approval] approver` logs simulated and 0 minutes. `plan` takes the same two options.

```bash
ontofactory run LFS-1 --repo ../larkspur-erp
```

`prove` checks `specs/<id>/contracts.py` against the code: verification, mutation check and trusted-boundary tests. It lists every refuted clause, uncovered requirement, vacuous or untested clause, failing test and unreadable requirement line, and exits 1 if there is any. `--ci` also fails a spec with an open or unreadable decision card, or one that changed after decide froze it in `approved.sha256`; with no item it proves every spec under `specs_dir`, reports a spec that fails to load without skipping the rest, and passes when there is no spec yet. `--no-trusted-run` checks that each trusted-boundary test exists, by parsing its file, and marks it `listed` instead of running it: for CI where another job runs the repository's tests on a real site. A listed test counts as trusted; a missing one fails. `--method` picks `exhaustive`, `property`, `sampled`, `symbolic` (CrossHair) or `verus`; the default `auto` is exhaustive up to 2,000,000 inputs.

```bash
ontofactory prove LFS-1 --repo ../larkspur-erp
```

`receipt` proves an item, writes `specs/<id>/receipt.md` and `receipt.json` (the evidence `ontology build` reads) and prints the receipt. Under "Requirements a decision card changed" the receipt lists each requirement that an answered card names when the answer is not the option the planner recommended, or picks no option, for the issue author to accept: the approver of record answered those cards, not the person who asked for the work (LFS-1's card D7 moved R13's effective date this way, and its receipt still called R13 trusted).

```bash
ontofactory receipt LFS-1 --repo ../larkspur-erp
```

`metrics` summarizes `factory-runs/lifecycle.json`: items by lane, abstentions, agent cost, change failure rate, escaped defects, and per item the stage results, receipt counts and lead time. Escaped defects are counted per merged item from the record's incident and follow-up items whose suspects name its PR; `lifecycle.metrics.escaped_defects` also takes follow-up issues and confirmed review findings on merged PRs from elsewhere, and counts each once per PR. `--router` adds the local router's scores on the held-out set.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

`replay` recomputes an item's decision lines in the factory log from what each line records (the issue text and labels the router read, the base and head), from git objects in the repository and from its untracked `.ontofactory/upstream/` snapshot, and prints `<seq> match` or `<seq> MISMATCH <detail>` per line. A route line is recomputed the way the runner decided it: at its base, with the base's `[router]` thresholds and `[rules]` modes, a router model trained in the process and the routing hits of the ontology built there, and it matches only when the lane, the part of the lane policy that set it, the snapshot digest, the thresholds, the modes, the router's provenance, the typed-fact lane and the hits that made it proof match too. A line of backend `md`, which Decision-1.1 answered, is recomputed from the reply it records and never by calling the service, once the snapshot and then the routing state rebuilt at its base have the digests the line records, so a line whose reply was changed is a MISMATCH, and so is a router-downgrade line after an `md` line that cannot be recomputed; a line of backend `rule` is recomputed from its issue text alone. A router-downgrade line is recomputed from the route line before it (whether it acted from the base's `router-downgrade` mode), an agent-escalation line from the agent line just before it, which records the agent's `RESULT` line, a check-escalation line by running the rules it names on the base and head it names, and a check line with `ontofactory check` on the base and head it names, in the lane the item's earlier lines set; a check line matches when its verdict and rule version do. A fail-to-pass line is recomputed from the tests base..commit adds or changes, read from git objects, and the test outcomes it records (replay runs no test), and a frozen-check line from the manifest, the check and its frozen version at its commit and the reviewer reply it records. It answers only the lines that the ontofactory commit given as `--at` (the full SHA) wrote, so run it from a checkout of that commit. It exits 0 only when every line matches, never calls GitHub and leaves the working tree as it found it. `--lean` prints the lean factory's verdict for each line instead (the keyword lane for a route line, `pass` for a check line, `none` for a downgrade, an escalation or a verification line), and `--graph FILE` or `--ontology FILE` recompute with that file in place of the code graph or the ontology replay builds, printing `<seq> ERROR <reason>` and exiting 1 for a line they cannot recompute. An empty ontology leaves the typed-fact rule no hits, so a route line it set comes back with the lane the rest of the policy gives.

```bash
ontofactory replay --repo ../larkspur-erp --record ../larkspur-erp/factory-runs/attempts.jsonl --item ITEM --at "$(git rev-parse HEAD)"
```

`check` runs the seven rules verify ends with on the change between two commits (full SHAs), read from git objects the way verify reads it, for an item (its spec directory at the head) in a lane, and prints each rule's verdict and findings. It exits 1 when a rule fired, never calls GitHub, and `--graph` and `--ontology` work as they do for `replay`. A rule that does not apply to the lane passes.

| Rule | Lane | Fires on |
| --- | --- | --- |
| B1 | proof | a framework call (`frappe.*`, `erpnext.*`) in a changed function that no trusted entry in the item's `contracts.py` names in its `guards`; `frappe._`, `frappe.throw` and `frappe._dict` are left out |
| B2 | both | a changed Python module that the item's `build-plan.md` names by neither path nor dotted module; test files are left out, and a package's `__init__.py` counts as named when the plan names a path in its folder |
| B3 | both | a changed function no test reaches through calls, through DocEvent dispatch (a test module that names a DocType reaches the handlers of its events), or as an `after_install` hook or `patches.txt` module |
| R-COPY | both | a new or changed field on a submittable DocType that does not set `no_copy` and `allow_on_submit` explicitly, or an `intent.md` that does not state Duplicate and Amend behaviour for it |
| R-MONEY | test | a changed function that reads or writes a Currency or Percent field, or a field `money_fields` lists, matched by field name in its code |
| R-ACCESS | test | changed DocPerm rows, a new or changed field with permlevel above 0, a changed `has_permission` or `permission_query_conditions` hook or a function they name, or a changed function that calls `get_roles`, `has_role` or `only_for` |
| R-GUARD | proof | a trusted entry whose `guards` is no Symbol, DocEvent, DocType or Field id of the ontology, so a prose guard fires |

Changed functions are the functions and methods under `graph_paths` whose syntax tree differs from the base's, outside test modules (`test_*.py`). What a function calls comes from the code graph (pyast at the head); which DocTypes are submittable, which flags a field states, and which typed fields a function reads and writes come from the ontology at the head. So `--ontology` with an empty file takes away only what the ontology supplies: field levels, Currency and Percent fields, submittable DocTypes, the DocEvent handlers B3 follows, and the ids R-GUARD resolves; a role call needs `--graph` to go, and a `money_fields` hit stays.

```bash
ontofactory check --repo ../larkspur-erp --base "$(git -C ../larkspur-erp merge-base main factory/LFS-1)" --head "$(git -C ../larkspur-erp rev-parse factory/LFS-1)" --item LFS-1 --lane proof
```

In Claude Code, `/pdd-plan LFS-1 --issue 1 --repo ../larkspur-erp` and `/pdd-prove LFS-1 --repo ../larkspur-erp` (from `.claude/commands/`) run the same commands and walk through the output without answering cards or touching `specs/`.

## Factory log

`factory-runs/attempts.jsonl` gets one JSON line for every stage attempt, route decision, agent call, human action (card answers, lane assignment, override, approval), push, CI round and end of an item, and the runner only appends to it, refusing any line the mission gate's log reader would refuse. Each line carries the sha256 of the line before it and the ontofactory commit the runner started from; the runner stops if that checkout moves. Before the next stage starts, the runner posts the line's sha256 as an `ontofactory/log/<item>` commit status on the commit the line names; a commit GitHub lacks goes to `refs/ontofactory/<item>/<sha>` first, and so does a fix line's commit, which check 4 compares with the head a block rule failed. Route lines carry the issue text as the router read it, what `replay` needs to recompute the lane (with the keyword rule's lane, the router's own lane, the concept hits, the typed-fact lane and the hits that made it proof, the `[rules]` modes of the lane policy and `lane_source`: keyword, router, typed-fact or abstention), and the digests of the ontology built at the base and of the `.ontofactory/upstream/` snapshot; once a line recorded a snapshot digest, no item routes against another snapshot, an agent stage that changes it fails, and a snapshot that holds a link is refused before any route line (the mission gate's copy of it fails on a link that points nowhere). A router lane below the keyword rule's gets a `router-downgrade` decision line right after the route line, `acted` true only in block mode; a plan_test or implement_test agent's `RESULT: needs proof lane` gets an `agent-escalation` decision line with `acted` true before the `lane:proof` label (implement_test's changes are undone and plan starts again in the proof lane); R-MONEY or R-ACCESS acting in the test lane gets a `check-escalation` decision line naming the rules, the base and the head, before the `lane:proof` label, and plan starts again in the proof lane; a person's no on card D0 is a human `lane` line before the `lane:test` label, and the commit that records it removes `contracts.py` and `checks.json`. Verify ends with a decision line per `ontofactory check` rule that `[rules]` does not turn off, with the base, the verified head, the rule version, the item's lane, the rule's mode and findings, and the digests of the code graph and ontology it read, `acted` true exactly when a rule in block mode fired; then the head gets an `ontofactory/check` status, a failure only when a line acted, that names what fired. Each time the tests pass in verify, a `fail-to-pass` decision line (`acted` true) records the base, the commit it tested, each test it ran with its outcome at the head and at the base, and the test it names, or none; each change to a frozen check that verify judges is a `frozen-check` decision line (`acted` true) with the path, the frozen and current digests, the assertion floor and the reviewer's `RESULT` line, after the reviewer's own agent line. Neither line names a head, so each goes on the commit the item's last line went on. When Decision-1.1 answered, the route line says backend `md` and carries its reply (answers, confidence, the model it names) under `md`, the sha256 of the state it read as `state_sha256`, the DocTypes of that state's facts and what trimming cut from it (`state_facts`, `state_trimmed`), the typed-fact hits it held (`typed_fact_in_state`), and who answered each question. Agent lines carry the four token counts and `cost_usd` of the call's last accounting record, the model ids and the Claude Code version its events report, and the reply's `RESULT` line, and the raw events go to `factory-runs/events/` as they arrived; a call that is not counted (no accounting record with all four counts and a cost: a refusal, a start failure, a call cut off before its first record) is logged as a failed, unmetered call and stops the run as systemic, as does a call whose events hold a credential shape or during which `.git/config` or `.git/hooks/` changed. Nothing a call that stops the run changed is committed, a fix attempt included. Agent-written code also runs outside agent calls (prove, the test runs, deploy and smoke), so a change to `.git/config` or `.git/hooks/` seen before a call refuses it, and one seen when a stage ends fails that stage, both as systemic. Once an item's calls cost the spend ceiling (60 USD of Claude Code's estimates by default), the next call is refused. The ci line names the head of the item's last push, and a CI wait that times out leaves the ci stage waiting instead of logging a failed round. The runner refuses to write from an ontofactory checkout with uncommitted changes, to a log whose chain is broken, for an item that pushed to `factory/<item>` before it had a line, and a lane or a resume for an item routed before the log began (restart it from intake). Restarting a human-lane item from intake logs a person's override first, and a re-route that would put an item that already planned in the human lane fails (use a new item id). `Runner.end(item, outcome)` writes the end line of a run that a cap or a stop rule (outcome `stopped`) or an infrastructure failure (`infra`) ended outside `run()`, and refuses a merged item, which `run()` ends delivered; the last end line counts. The log and the events stay out of commits; docs/DESIGN.md describes the log.

lifecycle.json keeps only the latest record of each stage and the fix attempts of the last verify loop, so rework is counted from the log. Counted from git and GitHub, factory/LFS-1 has 4 fix-attempt commits, 4 receipt commits, 4 pushed heads and 4 CI rounds, 3 of them failed, where lifecycle.json records 1 fix attempt and one pr and one ci stage. factory/LFS-3 has 4 fix-attempt commits, 3 receipt commits, 3 pushed heads and 3 CI rounds, 2 of them failed, where it records 0 fix attempts (`../experiments/rework-1/rework-1.json`).

## Evidence labels

| Label | Meaning |
| --- | --- |
| proved | every input in the declared finite domain was checked, and the target answered the same way twice for each. The proof covers only that domain, only inputs that pass `requires()`, and only a deterministic, pure target. |
| checked | hypothesis, random sampling or a CrossHair search found no counterexample. This is not a proof, even when CrossHair explored every path. |
| trusted | an assumed contract at a boundary the factory does not verify, such as `frappe.get_roles`, paired with a named test that passed. |
| uncovered | no evidence. A clause whose tool is missing (`unavailable`) lands here. |
| refuted | a counterexample, a clause that raised, or a failing trusted test. |

A requirement takes the weakest label of the clauses and trusted entries its intent map names: refuted, then uncovered, trusted, checked, proved. A green receipt on a wrong spec is worse than none, which is why decide comes before implement.

## Limits

Python verification is exhaustive or checked. A requirement is proved only when its domains are finite and their product is at most 2,000,000 inputs; anything larger is checked at best. Verus proves Rust crates only, so no Python spec gets a Verus proof.

The Microsoft-Decision-1.1 router backend (`systemone`) decides the lane: each question it answers usably is decided from its probabilities with the `[router]` thresholds, and the `[rules]` modes govern its lane as they govern the local model's, so by default it can raise the keyword rule's lane and not lower it. It needs access: `ONTOFACTORY_DECISION_ENDPOINT`, `ONTOFACTORY_DECISION_DEPLOYMENT`, and either `az login` or `ONTOFACTORY_DECISION_API_KEY`. With `az`, `ONTOFACTORY_DECISION_TENANT`, when set, names the tenant the token is for (`az account get-access-token --tenant`); unset, az uses its default. A reply that names an error, or that answers no question usably, stops the route stage, so the local model never takes its place unseen; a question it leaves unanswered goes to the local model, and the route's reasons say so. One live call on LFS-1 (2026-12-01) answered lane proof at 0.993. On the 60-item held-out set the local model scores 0.73 accuracy and 0.71 macro-F1 on the lane question. Claude Opus 5.5 wrote both the training and the held-out data on 2026-11-26, as two agents of one build session; the agent that wrote the held-out file was told not to read the training file. Git records both files in one commit, fec0d42, made from the operator's account with Claude Opus 5.5 as co-author, and no later commit touches either. The held-out rows share the training rows' model and session, so treat those numbers as an upper bound. When the router hands an item to the human lane, a person can send it on with `ontofactory run ITEM --lane test` (or `proof`, with `--by NAME`, default `[approval] approver`, and `--approver-kind person --active-minutes N` for a real person's decision). The route record keeps the router's answer and abstention and names who decided. An item routed before the factory log began (Larkspur's LFS-2) has no route line naming its issue, so it restarts from intake first.

Trusted-boundary tests run with `[tests] trusted_command`, or with this interpreter's pytest when it is empty. Larkspur's boundary tests need a Frappe site inside the sandbox container, so on the host they report `not run` or `missing` until `trusted_command` points at the container. A boundary counts as trusted only when its run reports at least one test, every one passed, and the command exited 0: a skip, an xfail or an empty collection is not a pass. A custom command whose output has no pytest or unittest summary is judged by its exit code alone.

Each lifecycle.json `receipt` counts clauses and trusted entries (proved, checked, trusted, uncovered, as docs/DESIGN.md defines them); its `requirements` key holds the per-requirement tally the receipt table shows.

The verifier imports the target into its own process, so every label assumes the code under test does not tamper with the verifier. The proof itself runs in a separate `python -I` process whose working directory is outside the repository, so no file in the repository can stand in for ontofactory or the standard library at startup.

Agents run as the operator's user. Issue text reaches them only as quoted data. Claude Code runs with `--restricted`, `--safe-mode`, `--strict-mcp-config`, manual permission mode with prompts off and only the tools each stage needs (no shell for the reviewers, `python -P -m py_compile` for the planners, pytest, `python -m py_compile` and `python -m ruff` for implement and fix); `git`, `gh`, `docker`, `curl` and `wget` are always denied, a call may spend at most 10 USD, and the environment is an allowlist with no credential variable. It refuses to start while a key, token, gateway or other host variable is set, when the binary is not the pinned build, when managed settings would apply, or when az's default account is in another tenant than `ONTOFACTORY_ENGINE_TENANT`. A test is still code, so an implement or fix agent that follows an injected instruction can run code on the host; running those stages in a container or under a separate user without `gh` or `az` credentials is not built yet. The path guard sees what git sees, so it does not check gitignored files.

`ontology build` reads each spec's `receipt.json` and confirms the contracts and trusted entries it shows proved, checked or passed, as long as the spec still has the hash the receipt was written for. Code-graph edges that graphify only inferred are confirmed against the source or dropped, and impact analysis follows confirmed calls only.

Approvals in the Larkspur sandbox are simulated. The approve stage, the pull request body and the receipt all name `sandbox-operator (simulated Larkspur approver)` and say that no person reviewed the change.

Frappe core extracted to `.ontofactory/upstream/frappe-core` gets symbol ids under `frappe-core.` rather than `frappe.core.`, because a config path cannot name its package.

The brief against a control of random concepts at the same token budget (docs/DESIGN.md, Measurement) has not run. `metrics` reports it as not run.

## Test integrity

Verify refuses a branch that deletes test files, removes `test_` functions, or adds skip or expected-failure markers relative to the default branch (`lifecycle/integrity.py`). An obsolete test is a decision for a person, not for the agent.

A test counts as failing on the base only when it ran and failed or errored, or when its module could not import the code it tests (`ImportError` or `ModuleNotFoundError` with no test summary, the rule the mission gate applies to bench modules). A run that never reached the test (the sandbox down, a skip, nothing collected) does not count, so it cannot stand in for a test that shows the change. Base runs check out the base in the working tree, lay the branch's test-side files over it (test files, `conftest.py` and anything under a `tests` or `test` directory), and check the branch out again; they refuse a tree with uncommitted changes to tracked files.

The frozen checks are the files of the trusted entries' tests in `contracts.py` and the `.py` files `build-plan.md` names under "Smoke scenarios". The checks agent may write those files and nothing else, and a check on a protected path or outside the repository fails plan before the agent runs. At each verify attempt, integrity reads the manifest, each check and its frozen version from git objects at HEAD: a check that changed and lost a function, lost an assertion (assert statements, `assert*`, `fail` and `raises` calls, `raise AssertionError`) or gained a skip marker is refused; any other change goes to the check reviewer, and only `RESULT: same strength` accepts it. An accepted version is not reviewed again, and a frozen check with uncommitted changes is refused before any review. A refusal fails verify for a person to decide.
