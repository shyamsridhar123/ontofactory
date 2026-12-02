# ontofactory

ontofactory is a software factory. It takes a GitHub issue through twelve stages, from intake to a merged, deployed and smoke-tested change. AI agents write the plan, the code and the fixes. Microsoft Decision-1.1 picks the lane for each issue from the issue text. The lane decides how much proof a change needs: tests only, a formal spec with Proof-Driven Development, or a person. The code graph and the ontology feed the agents' briefs and impact lists and the check rules that end verify. Every decision goes into a hash-chained log that `ontofactory replay` can recompute.

The test bed is [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp), an ERPNext v16.61.0 sandbox for the fictitious Larkspur Field Supply Co.

| Document | What it covers |
| --- | --- |
| This README | What the factory does, how to install, configure and run it |
| [docs/DESIGN.md](docs/DESIGN.md) | Internals: package layout, ontology, router, PDD, engine, factory log, replay |
| [docs/EVIDENCE.md](docs/EVIDENCE.md) | The measurements behind design choices, with links to the experiments |
| [docs/HISTORY.md](docs/HISTORY.md) | Designs the factory used before and why they changed |

## How it works

### Stages

| Stage | What happens | Lanes |
| --- | --- | --- |
| intake | Reads the GitHub issue. | all |
| route | Picks the lane and the work type, then posts `lane:` and `type:` labels and a comment on the issue. | all |
| plan | Agents write `specs/<item-id>/`: requirements, a build plan and, in the proof lane, decision cards, an executable spec and frozen checks. | test, proof |
| decide | Waits until a person answers every decision card, then freezes the spec. | proof |
| implement | An agent writes the code on branch `factory/<item-id>`. | test, proof |
| verify | Runs the tests, the proof and the checks. A fix agent works on each failure until verify passes or `[pdd] max_fix_attempts` runs out. | test, proof |
| pr | Opens a pull request whose body carries the receipt. | test, proof |
| ci | Waits for the GitHub Actions checks on the pushed head. | test, proof |
| approve | Records the configured approver, or waits for a person. | test, proof |
| merge | Squash-merges the pull request at the verified head. | test, proof |
| deploy | Runs `[deploy] command` on the default branch. | test, proof |
| smoke | Runs `[smoke] command`. | test, proof |

A human-lane item stops after route. An incident starts with an extra stage, observe, before intake. A stage that waits for a person, or fails, stops the run, and the next `ontofactory run` starts again at that stage.

### Routing

Route runs once per item, at the commit where `factory/<item-id>` starts. It uses the `[router]` settings and `[rules]` modes of that commit and the issue text. It reads no code graph and no ontology. It asks three questions:

| Question | Answers |
| --- | --- |
| `work_type` | feature, bug, incident, question, chore |
| `lane` | proof (money, approvals, pricing or permissions logic), test (an ordinary change), human (a person must decide first) |
| `touches_money_or_access` | yes or no |

With backend `md1`, or `auto` while `ONTOFACTORY_DECISION_ENDPOINT` is set, Microsoft Decision-1.1 answers the questions. It reads a JSON state that `router/state.py` builds from the issue alone: its id, title, body and labels. The state is at most 8,000 characters. When it is longer, the end of the body goes, and the state counts the characters that went under `trimmed`.

Decision-1.1 reads the issue text alone. Two preregistered evaluations compared its lanes with and without code-graph and ontology facts in its state:

- On 208 written Larkspur items, it acted on the agreed lane for 97.1% of them with the facts and for 97.1% with the text alone (p = 1.0).
- On 201 real frappe/erpnext issues, labelled from the changes that fixed them, the facts scored 83.1% against 78.1% for the text alone. Another issue's facts also scored 83.1%, so the gain cannot be credited to what the facts say. Through the lane policy below, with every router rule in block mode (larkspur-erp 388125e's `[rules]`), the three arms scored 84.6% (facts), 85.1% (text) and 85.6% (another issue's facts). Over all 300 sampled issues, the facts cost 2.3 times the input tokens.

Both tests have limits. The first used model-written items, and the second used model-made labels with moderate agreement. Each ran on one Decision-1.1 deployment on one day. Neither test sent labels, and the second removed screenshot markup from each body. The factory sends the issue's labels and its raw body, so for an issue with labels or screenshots it sends a request that neither test measured. [docs/EVIDENCE.md](docs/EVIDENCE.md#decision-11) gives the limits in full.

`router/policy.py` turns the answers into a lane:

1. A choice is decided when its top probability reaches `act_threshold` (0.70). A yes or no is decided at `noul_yes` (0.80) or above, or at `noul_no` (0.20) or below.
2. An undecided lane whose top answer is human abstains to the human lane. Any other undecided lane, or an undecided money-or-access answer, abstains to the proof lane. When that abstention sets the live lane, plan adds decision card D0: "Does this change alter money or access logic?" A person's no on D0 moves the item to the test lane.
3. A yes on money or access raises a test lane to proof.
4. The keyword rule is the floor: human for a title phrased as a question, proof when its money or access words match, test otherwise. The live lane is the stricter of the keyword lane and the router's lane, in the order test, proof, human.
5. `[rules]` modes decide when the router's lane acts. With the defaults, the router can raise the lane above the keyword lane but cannot lower it. A router lane below the keyword lane is a router downgrade. It is logged in shadow, and it acts only when `router-downgrade` is `block`.

The route line records which part set the lane, as `lane_source`: keyword, router or abstention. It also records the rule version, 8. Rule version 8 took the code-graph and ontology facts out of Decision-1.1's state, and rule version 7 retired the typed-fact rule, which raised a lane to proof on role and money concept hits. [docs/HISTORY.md](docs/HISTORY.md) says why.

A failed call stops the route. When the reply names an error, or answers no question usably, route fails and no other model sets the lane. When Decision-1.1 leaves one question unusable, the local model answers that question, and a reason line says so. Backend `md1` without an endpoint is a configuration error.

Two backends need no service. Backend `local` is a multinomial logistic regression over word n-grams of the issue text, trained on `router/data/routing_train.jsonl`. Backend `rule` is the keyword rule alone, with no model. It is the lean factory's router.

The router ignores `lane:` and `type:` labels on the issue, because route posts its own answers there.

The code graph and the ontology are not part of routing. They feed the ontology brief and the impact list that agents get, and the `ontofactory check` rules that end verify.

### Proof lane and test lane

The proof lane follows Proof-Driven Development (PDD) as GitHub Next and Microsoft Research describe it for PDD Kit:

1. Plan writes `intent.md` (requirements R1 to Rn and an intent map), `decision-cards.md`, `contracts.py` (the executable spec) and `build-plan.md`. A separate agent call writes the trusted-boundary tests and smoke scenarios that the spec names. `checks.json` freezes their digests.
2. Decide waits until every card has an answer and an approver, then writes the spec hash to `approved.sha256`.
3. Implement writes the code. Verify proves the spec, runs the mutation check, the trusted-boundary tests and the repository tests.

The test lane is for ordinary changes. Plan writes `intent.md` and `build-plan.md` only. Decide is skipped. Verify runs the repository tests, and the receipt says that no proof was attempted.

A test-lane agent can move an item to the proof lane. When the plan_test or implement_test agent replies `RESULT: needs proof lane`, plan starts again in the proof lane.

| PDD Kit | ontofactory |
| --- | --- |
| Plain-language requirements | The GitHub issue, then R1 to Rn in `specs/<item-id>/intent.md` |
| Decision cards | `specs/<item-id>/decision-cards.md`; decide waits until every card has an answer and an approver |
| Intent artifact | `intent.md`, with a map from each requirement to clause (C) and trusted (T) ids |
| Formal spec | `specs/<item-id>/contracts.py`: `Spec`, `requires`, `ensures` and `trusted` over finite domains |
| Trusted boundary | `spec.trusted(...)`, which names the framework call, the assumption and the test that checks it |
| Verus check | An exhaustive check of every declared input (proved), or a CrossHair search (checked). Verus reports unavailable, because every target is a Python function. |
| Mutation check per `ensures` clause | AST mutants of the target; a clause that kills none is vacuous |
| Spec landscape | `ontofactory plan` prints it; `ontofactory receipt` fills it with evidence |
| PR as receipt | The `## Receipt` section of the pull request body |

### Verification

Verify runs these checks in both lanes:

- Test integrity. Verify refuses a branch that deletes test files, removes `test_` functions or adds skip or expected-failure markers (`lifecycle/integrity.py`). Removing an obsolete test is a decision for a person.
- A test that fails on the base. Verify runs each test that the branch adds or changes, one at a time. It runs each test at the head, then at the base with the branch's test files laid over it. The receipt names the first test that fails at the base. Without one, the fix agent is told to write one.
- Frozen checks, in the proof lane. A frozen check that loses a function or an assertion, or gains a skip marker, is refused. Any other change goes to a reviewer agent that can change nothing. Only `RESULT: same strength` accepts it.
- `ontofactory check`. Seven rules run over the code graph, the ontology and the diff (see [check](#check)). In `shadow` mode, the default, a rule only logs. In `block` mode a rule that fires fails verify and hands its findings to the fix agent. R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane instead.

The receipt also lists each requirement that an answered decision card may have rewritten, for the issue author to accept.

### Evidence labels

| Label | Meaning |
| --- | --- |
| proved | Every input in the declared finite domain was checked, and the target answered the same way twice for each. The proof covers only that domain, only inputs that pass `requires()`, and only a deterministic, pure target. |
| checked | Hypothesis, random sampling or a CrossHair search found no counterexample. This is not a proof, even when CrossHair explored every path. |
| trusted | An assumed contract at a boundary the factory does not verify, such as `frappe.get_roles`, paired with a named test that passed. |
| uncovered | No evidence. A clause whose tool is missing (`unavailable`) lands here. |
| refuted | A counterexample, a clause that raised, or a failing trusted test. |

A requirement takes the weakest label of the clauses and trusted entries its intent map names: refuted, then uncovered, trusted, checked, proved. A green receipt on a wrong spec is worse than no receipt. That is why decide comes before implement.

### The factory log

`factory-runs/attempts.jsonl` gets one JSON line for each stage attempt, route decision, agent call, human action, push, CI round and end of an item. The runner only appends to it. Each line holds the sha256 of the line before it and the ontofactory commit the runner started from. Before the next stage starts, the runner posts each line's sha256 as an `ontofactory/log/<item-id>` commit status.

`factory-runs/lifecycle.json` keeps only the latest record of each stage. Count rework from the log, not from lifecycle.json. The log, `lifecycle.json` and the raw agent events under `factory-runs/events/` stay out of commits. [docs/DESIGN.md](docs/DESIGN.md#the-factory-log) lists what each kind of line records.

### The engine

The agents run headless in Claude Code 2.1.295, the build whose sha256 `engine/claude.py` pins. They run on the Microsoft Foundry deployment that `[engine] model` names, such as `claude-opus-5`. Claude Code signs in through the operator's `az login`, with no API key.

Each call is fenced:

- Claude Code runs with `--restricted`, `--safe-mode`, `--strict-mcp-config` and manual permission mode with prompts off.
- The call gets only the tools its stage needs. Reviewers get no shell. Planners may run `python -P -m py_compile`. Implement and fix may run pytest, `python -m py_compile` and `python -m ruff`.
- `git`, `gh`, `docker`, `curl` and `wget` are always denied.
- The child environment is an allowlist with no credential variable.
- A call may spend 10 USD and an item 60 USD, by Claude Code's own estimates.

The engine refuses to start when:

- an API key, token or gateway variable is set;
- the binary is not the pinned build;
- managed settings would apply;
- az's default account is in another tenant than `ONTOFACTORY_ENGINE_TENANT`.

Three events stop the run: a call without an accounting record, a call whose events hold a credential shape, and a change to `.git/config` or `.git/hooks/`. Nothing such a call changed is committed.

The runner fences paths too. The planning agents may change only `specs/<item-id>/`. Implement and fix may change nothing under `specs/` (except to append a card to their own item's `decision-cards.md`), `.ontofactory/`, `.claude/`, `.github/`, `.gitattributes`, `.gitmodules`, `factory-runs/` or `[project] protected_paths`. A stage that changes anything else fails, and the runner restores those paths. Only a person answers a card: the runner empties any answer or approver an agent writes on a new card. The runner's own git never runs repository hooks. `gh` makes every GitHub API call: issues, labels, comments, pull requests, checks, merges and commit statuses. git pushes and pulls.

## Install

```bash
uv sync
uv run ontofactory --help
```

ontofactory needs Python 3.11 or later. The runtime uses only the standard library. The `verify` extra adds hypothesis. The factory finds optional tools through `[tools]` in the config, then this checkout's `.tools/` folder, then PATH. A missing tool is reported as unavailable.

| Tool | Used for | Default location |
| --- | --- | --- |
| graphify 0.9.91 or later | The code graph (`index`, `ontology build`); Python's `ast` module when graphify is missing | `.tools/graphify/Scripts/graphify.exe` (`bin/graphify` off Windows) |
| CrossHair | `prove --method symbolic` | `.tools/verify/Scripts/crosshair.exe` (`bin/crosshair` off Windows) |
| hypothesis | Property checks on domains too large to enumerate | the `verify` extra |
| Claude Code 2.1.295 | The agents. The engine runs only the build whose sha256 `engine/claude.py` pins. | `[engine] command` |
| `az`, `gh` | Sign-in for the engine and Decision-1.1; issues, pull requests and commit statuses | PATH, signed in |

graphify reads a temporary copy of the sources and writes only under `.ontofactory/cache/`. It runs with `GRAPHIFY_NO_AUTO_REFRESH=1`, so it never rewrites your global graphify skill files.

## Configuration

Each target repository has `.ontofactory/config.toml`. Every key has a default. An unknown section or key is an error. The Larkspur sandbox uses:

```toml
[project]
app_package = "larkspur"
github = "shyamsridhar123/larkspur-erp"
default_branch = "main"
protected_paths = ["sandbox/", "tests/smoke/run.py", "tests/smoke/observe.py"]

[ontology]
doctype_sources = ["larkspur", ".ontofactory/upstream/erpnext", ".ontofactory/upstream/frappe-core"]
modules = ["Selling", "Stock", "Setup", "Accounts", "Core", "Larkspur"]
code_paths = ["larkspur"]
graph_paths = ["larkspur"]

[engine]
command = "../ontofactory/.tools/claude/2.1.295/claude.exe"
model = "claude-opus-5"
max_turns = 60

[router]
backend = "md1"

[rules]
router-downgrade = "block"

[tests]
command = "bash sandbox/test-app.sh"
trusted_command = "bash sandbox/test-app.sh --module {module} --test {name}"
reset_command = "bash sandbox/test-app.sh --drop"

[deploy]
command = "bash sandbox/deploy.sh"

[smoke]
command = "python tests/smoke/run.py"

[approval]
approver = "sandbox-operator (simulated Larkspur approver)"
card_approvers = ["sandbox-operator"]

[tools]
graphify = "../ontofactory/.tools/graphify/Scripts/graphify.exe"
crosshair = "../ontofactory/.tools/verify/Scripts/crosshair.exe"
```

| Section | Key | Default | Meaning |
| --- | --- | --- | --- |
| `[project]` | `name` | the folder name | The project name in the approval comment, and in `lifecycle.json` when `github` is empty |
| | `github` | empty | `owner/repo` |
| | `app_package` | empty | The app under change, such as `larkspur` |
| | `default_branch` | `main` | The branch items start from and merge into |
| | `protected_paths` | empty | Paths implement and fix may not change; a trailing `/` names a folder |
| `[ontology]` | `doctype_sources` | empty | Folders with `*/doctype/<name>/<name>.json` |
| | `modules` | empty (all) | Frappe modules to keep |
| | `code_paths` | empty | Source folders the ontology build reads for handlers, controllers, custom fields and spec targets |
| | `graph_paths` | empty | Source folders for the code graph |
| | `money_fields` | empty | `"DocType.fieldname"` of fields R-MONEY treats as money besides Currency and Percent fields |
| `[router]` | `backend` | `auto` | `auto`, `md1`, `local` or `rule` |
| | `act_threshold` | 0.70 | A choice question is decided at this top probability |
| | `noul_yes`, `noul_no` | 0.80, 0.20 | A yes or no question is decided at or beyond these |
| `[pdd]` | `specs_dir` | `specs` | Where item specs live |
| | `max_fix_attempts` | 3 | Fix-agent attempts per verify |
| `[tests]` | `command` | this interpreter's pytest | The repository tests, which verify runs in both lanes |
| | `trusted_command` | this interpreter's pytest | One trusted-boundary test: `{test}` is its id, `{module}` the dotted module of its file and `{name}` its last `::` part |
| | `reset_command` | empty | Runs before and after a test run at the base, so the base gets a fresh test environment |
| `[engine]` | `command` | `claude` | The pinned Claude Code binary |
| | `model` | empty | The Foundry deployment; the engine needs it |
| | `max_turns` | 60 | Turns per agent call |
| `[deploy]` | `command` | empty (skipped) | The deploy command |
| `[smoke]` | `command` | empty (skipped) | The smoke command |
| `[approval]` | `approver` | empty (a person approves) | A simulated approver for a sandbox |
| | `card_approvers` | empty (any name) | Names an `Approved by:` line must start with |
| `[tools]` | `graphify`, `crosshair` | empty | Tool paths; a relative path is relative to the repository root, a bare name is looked up on PATH |

With `trusted_command` set, verify refuses a run at the base until `reset_command` is set too. Otherwise the base would reuse the test site that the head's run migrated.

### Rules

`[rules]` gives one of three modes to each of the 11 rule ids. `block` acts on the rule. `shadow` only logs it. `off` drops it and writes no line.

| Rule | Default | In `block` mode |
| --- | --- | --- |
| `router-escalation` | block | A router lane above the keyword lane sets the lane |
| `strictest-path-abstention` | block | A router abstention above the keyword lane sets the lane |
| `router-downgrade` | shadow | A router lane below the keyword lane sets the lane |
| `brief-impact` | block | Agents get the ontology brief and the impact text; in `shadow` or `off` they get neither |
| `B1`, `B2`, `B3`, `R-COPY`, `R-MONEY`, `R-ACCESS`, `R-GUARD` | shadow | A rule that fires fails verify, and the fix agent gets its findings until it stops firing or `max_fix_attempts` runs out. No head with a failing `ontofactory/check` status is pushed. |

### Environment variables

| Variable | Needed for |
| --- | --- |
| `ANTHROPIC_FOUNDRY_RESOURCE` | The engine: the bare name of the Foundry resource |
| `ONTOFACTORY_ENGINE_TENANT` | The engine: the tenant az's default account must be in |
| `ONTOFACTORY_DECISION_ENDPOINT` | Decision-1.1: the https endpoint; with backend `auto` it selects Decision-1.1 |
| `ONTOFACTORY_DECISION_DEPLOYMENT` | Decision-1.1: the deployment name |
| `ONTOFACTORY_DECISION_TENANT` | Decision-1.1, optional: the tenant for `az account get-access-token --tenant` |
| `ONTOFACTORY_DECISION_API_KEY` | Decision-1.1, optional: an `api-key` header in place of an az token |
| `ONTOFACTORY_DECISION_TIMEOUT` | Decision-1.1, optional: the request timeout in seconds (default 20) |

### Commits and commands

Commit `config.toml` on the default branch before `ontofactory run`. The runner commits what each stage may change and nothing else. Commits leave out the run record and log under `factory-runs/` (`lifecycle.json`, `attempts.jsonl`, `attempts.anchored`, `events/` and the `*.gh.jsonl` call logs), `.ontofactory/ontology.json`, `.ontofactory/cache/`, `.hypothesis/` and `.pytest_cache/`. Other files under `factory-runs/` can be committed, such as Larkspur's `errorlog-baseline.json`.

Deploy, smoke, reset and test commands run without a shell. In the deploy, smoke and reset commands, `{item}` becomes the item id. On Windows a backslash stays a path separator. Put quotes around an argument that holds spaces, such as `"C:\Program Files\Git\bin\bash.exe"`. A bare `bash` can resolve to WSL's `bash.exe`; give the full path to Git Bash if that happens.

## Commands

Every command takes `--repo` (default: the current folder). Exit codes: 0 done, 1 a check failed, 2 a usage or configuration error.

### index

`index` builds the code graph of `graph_paths` and saves it to `.ontofactory/cache/code-graph.json`. `--backend` is `auto` (graphify, else pyast), `graphify` or `pyast`.

```bash
ontofactory index --repo ../larkspur-erp
```

### ontology

`ontology build` builds the ontology from DocType metadata, hooks, source, specs, receipts and the code graph, and saves `.ontofactory/ontology.json`. `ontology stats` and `ontology validate` read the saved file.

```bash
ontofactory ontology build --repo ../larkspur-erp
```

### brief

`brief` prints the ontology brief an agent prompt gets for a text, at most `--max-tokens` (default 400, estimated as characters / 4). A link or an image tag in the text names no concept: an http or https URL, the target of a markdown link or image, or a whole HTML `<img>` tag.

```bash
ontofactory brief --repo ../larkspur-erp "Sales orders with big discounts need a manager to approve them"
```

### route

`route` routes an issue text as the factory would, from the text alone. It prints the lane, the part of the lane policy that set it, the work type, each answer's probabilities and the reasons. `--json` prints the full decision. `--backend` overrides `[router] backend`.

```bash
ontofactory route --repo ../larkspur-erp "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

### plan

`plan` runs intake, route and plan for an item, then prints its spec landscape and decision cards. It never runs decide. `--issue` names the GitHub issue the first time. `--replan` runs plan again after cards are answered.

```bash
ontofactory plan LFS-1 --issue 1 --repo ../larkspur-erp
```

### run

`run` starts or resumes an item. It stops when a stage waits for a person or fails, and its `next:` line says why.

- `--restart-from <stage>` runs a stage and every later stage again.
- `--incident TITLE --body TEXT --suspects PR_URL` opens an incident issue and runs it.
- `--lane test` or `--lane proof` sends a human-lane item on; `--by NAME` names who decided (default: `[approval] approver`).
- `--approver-kind person|simulated|agent` and `--active-minutes` record who acted in the run and for how long. Without them, a sandbox with an `[approval] approver` logs simulated and 0 minutes. `plan` takes the same two options.

When the implement or fix agent finds that the contract cannot be met, it appends a decision card, and the run goes back to wait at decide.

```bash
ontofactory run LFS-1 --repo ../larkspur-erp
```

### prove

`prove` checks `specs/<item-id>/contracts.py` against the code: verification, the mutation check and the trusted-boundary tests. It lists every refuted clause, uncovered requirement, vacuous or untested clause, failing test and unreadable requirement line, and exits 1 if there is any.

- `--ci` also fails a spec with an open or unreadable decision card, or one that changed after decide froze it. With no item, it proves every spec under `specs_dir`, and it passes when there is no spec yet.
- `--no-trusted-run` checks that each trusted-boundary test exists and marks it `listed`, without running it. Use it in CI where another job runs the tests on a real site.
- `--method` is `exhaustive`, `property`, `sampled`, `symbolic` (CrossHair) or `verus`. The default, `auto`, is exhaustive up to 2,000,000 inputs.

```bash
ontofactory prove LFS-1 --repo ../larkspur-erp
```

### receipt

`receipt` proves an item, writes `specs/<item-id>/receipt.md` and `receipt.json`, and prints the receipt. `receipt.json` is the evidence that `ontology build` reads.

```bash
ontofactory receipt LFS-1 --repo ../larkspur-erp
```

### metrics

`metrics` summarizes `factory-runs/lifecycle.json`: items by lane, abstentions, agent cost, change failure rate, escaped defects, and per item the stage results, receipt counts and lead time. `--router` adds the local router's scores on the held-out set.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

### replay

`replay` recomputes an item's decision lines in the factory log and prints `<seq> match` or `<seq> MISMATCH <detail>` for each line. It reads only the log, git objects in the repository and the untracked `.ontofactory/upstream/` snapshot. It never calls GitHub or Decision-1.1, and it leaves the working tree as it found it. It answers only the lines that the ontofactory commit given as `--at` wrote, so run it from a checkout of that commit. It exits 0 only when every line matches.

- `--lean` prints the lean factory's verdict for each line instead.
- `--graph FILE` and `--ontology FILE` recompute with a saved code graph or ontology in place of the ones replay builds.

```bash
ontofactory replay --repo ../larkspur-erp --record ../larkspur-erp/factory-runs/attempts.jsonl --item LFS-1 --at "$(git rev-parse HEAD)"
```

### check

`check` runs the seven rules that end verify on the change between two commits (full SHAs), for an item in a lane, and prints each rule's verdict and findings. It exits 1 when a rule fired and never calls GitHub. `--graph` and `--ontology` work as they do for `replay`. A rule that does not apply to the lane passes.

| Rule | Lane | Fires on |
| --- | --- | --- |
| B1 | proof | A framework call (`frappe.*`, `erpnext.*`) in a changed function that no trusted entry in the item's `contracts.py` names in its `guards`. `frappe._`, `frappe.throw` and `frappe._dict` are left out. |
| B2 | both | A changed Python module that the item's `build-plan.md` names by neither path nor dotted module. Test files are left out. |
| B3 | both | A changed function that no test reaches through calls, through DocEvent dispatch, or as an `after_install` hook or `patches.txt` module. |
| R-COPY | both | A new or changed field on a submittable DocType that does not set `no_copy` and `allow_on_submit` explicitly, or an `intent.md` that does not state Duplicate and Amend behaviour for it. |
| R-MONEY | test | A changed function that reads or writes a Currency or Percent field, or a field `money_fields` lists. |
| R-ACCESS | test | Changed DocPerm rows, a new or changed field with permlevel above 0, a changed `has_permission` or `permission_query_conditions` hook, or a changed function that calls `get_roles`, `has_role` or `only_for`. |
| R-GUARD | proof | A trusted entry whose `guards` is no Symbol, DocEvent, DocType or Field id of the ontology. |

```bash
ontofactory check --repo ../larkspur-erp --base "$(git -C ../larkspur-erp merge-base main factory/LFS-1)" --head "$(git -C ../larkspur-erp rev-parse factory/LFS-1)" --item LFS-1 --lane proof
```

### Claude Code commands

In Claude Code, `/pdd-plan LFS-1 --issue 1 --repo ../larkspur-erp` and `/pdd-prove LFS-1 --repo ../larkspur-erp` (from `.claude/commands/`) run the same commands. They walk through the output without answering cards or editing `specs/`.

## Limits

- Python verification is exhaustive or checked. A requirement is proved only when its domains are finite and their product is at most 2,000,000 inputs. Anything larger is checked at best. Verus proves Rust crates only, so no Python spec gets a Verus proof.
- The verifier imports the target into its own process, so every label assumes that the code under test does not tamper with the verifier. The proof runs in a separate `python -I` process whose working folder is outside the repository.
- A trusted-boundary test counts as trusted only when its run reports at least one test, every test passed, and the command exited 0. A skip, an xfail or an empty collection is not a pass. A custom command whose output has no pytest or unittest summary is judged by its exit code alone.
- Agents run as the operator's user. Issue text reaches them only as quoted data. A test is still code, so an implement or fix agent that follows an injected instruction can run code on the host. Running those stages in a container, or as a separate user without `gh` or `az` credentials, is not built.
- The path guard sees what git sees, so it does not check gitignored files.
- `[rules]` has a soft block mode only: a block rule stops the push. A hard mode, where merge also waits for a person, is not built.
- Approvals in the Larkspur sandbox are simulated. The approve stage records `sandbox-operator (simulated Larkspur approver)` and comments on the pull request that the approval is simulated, not a review by a real person. The receipt says that approvals in the sandbox are simulated.
- An item routed before the factory log began has no route line. Restart it from intake (`--restart-from intake`) before it can resume.
- The control experiment for the brief, against random concepts at the same token budget, has not run. `metrics` reports it as not run.
