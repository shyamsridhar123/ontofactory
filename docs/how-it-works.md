# How it works

This page follows a GitHub issue through ontofactory: the stages, how route picks a lane, what each lane and verify do, and the factory log. [DESIGN.md](DESIGN.md) covers the internals.

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/pipeline-dark.svg">
    <img src="assets/pipeline-light.svg" alt="The twelve stages in order: intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy and smoke. A human-lane item stops after route. In the Python test lane, decide is skipped." width="100%">
  </picture>
</p>

## Stages

The installed factory runs the same stage sequence for both paths. Routing decides how an issue is handled; [enrollment](configuration.md#bend-enrollment-and-backout) decides whether Bend is required. A routing label is not permission to skip an enrolled check.

| Stage | Python-only checkout (default) | Bend-enrolled item |
| --- | --- | --- |
| intake | Reads the issue. If `[intake] allow` is set, allowed logins must have opened it and applied `factory:go`. | Same issue and intake filter. |
| route | Posts the lane, work type and a comment. A human-lane item waits for a decision. | Same router; its decision cannot waive Bend. |
| plan | Agents draft requirements and a build plan. The proof lane adds contracts, cards and frozen checks. | Agents draft `bend.json`, `intent.md`, `LAWS.bend`, cards and a build plan. Separate roles review intent and scope, and write the declared boundary tests. |
| decide | Skips the test lane. In the proof lane a person answers the cards, then the runner freezes the spec. | A person answers the cards and [approves both digests](commands.md#bend-approval) in protected operator state. Drafts and agent reviews are not approval. |
| implement | An agent writes code on `factory/<item-id>`. | Separate agent calls write the declared component and Python glue, then the proof. Neither writer can change the approved laws or issue a verdict. |
| verify | Runs tests and static checks, plus proof checks in the proof lane. A separate agent then reviews the diff. Fix attempts are bounded. | An independent kernel checks every mapped law against the committed subject. The gate builds the CPU executable, runs frozen boundary and repository tests, and requires a new or changed test that fails on the base but passes on the candidate. Only then does the host publish a receipt. |
| pr | Opens a PR with the receipt. | Waits without a [release policy](bend-release.md). With authorization, publishes the exact reference receipt commit or checks the existing operator-published Frappe PR. |
| ci | Waits for Actions on the pushed head, or uses the configured App's `factory-ci` check. | Independently fetches the remote head and base, repeats verification and retains the tested bytes. The named App posts `ontofactory-bend-ci` for that head. |
| approve | Records the configured sandbox approver or waits for a person. | Requires a current approval from an allowlisted human reviewer on that exact PR head. Law approval and simulated reviews do not count. |
| merge | Squash-merges the verified head. | Rechecks review, App check and [branch policy](bend-release.md#branch-policy); verifies the squash has the approved parent and the entire CI-tested tree. |
| deploy | Runs `[deploy] command` if configured. | Checks that the remote default branch still names the squash, then activates only the CI-retained executable and adapter at the authorized disposable destination. |
| smoke | Runs `[smoke] command` if configured; can roll back on failure. | Exercises the deployed adapter and executable offline. On failure it tries to restore and retest the last good bundle, or leaves nothing active without a valid baseline. The failed release stays failed. |

Frappe stops at CI unless the operator also authorizes a [private cold-site upgrade](bend-frappe.md#first-upgrade-of-a-private-cold-site). In that case, deploy migrates a copy of the Python baseline with the retained package. Smoke must restore that backup on a fresh stack before the journal selects it.

A human-lane item stops after route. An incident starts with an extra stage, observe, before intake. A wait or failure stops the run; an enrolled item also rechecks its evidence on resume. See [recovery by outcome](commands.md#recover-a-bend-item).

## Routing

Route runs once per item, at the commit where `factory/<item-id>` starts. It uses the `[router]` settings and `[rules]` modes of that commit and the issue text. It reads no code graph and no ontology. It asks three questions:

| Question | Answers |
| --- | --- |
| `work_type` | feature, bug, incident, question, chore |
| `lane` | proof (money, approvals, pricing or permissions logic), test (an ordinary change), human (a person must decide first) |
| `touches_money_or_access` | yes or no |

With backend `md1`, or `auto` while `ONTOFACTORY_DECISION_ENDPOINT` is set, Microsoft Decision-1.1 answers the questions. It reads a JSON state that `router/state.py` builds from the issue alone: its id, title, body and labels. The state is at most 8,000 characters. When it is longer, the end of the body goes, and the state counts the characters that went under `trimmed`.

`router/policy.py` turns the answers into a lane:

1. A choice is decided when its top probability reaches `act_threshold` (0.70). A yes or no is decided at `noul_yes` (0.80) or above, or at `noul_no` (0.20) or below.
2. An undecided lane whose top answer is human abstains to the human lane. Any other undecided lane, or an undecided money-or-access answer, abstains to the proof lane. On the Python path, when that abstention sets the live lane, plan adds decision card D0: "Does this change alter money or access logic?" A person's no on D0 moves the item to the test lane.
3. A yes on money or access raises a test lane to proof.
4. The keyword rule is the floor: human for a title phrased as a question, proof when its money or access words match, test otherwise. The live lane is the stricter of the keyword lane and the router's lane, in the order test, proof, human.
5. `[rules]` modes decide when the router's lane acts. With the defaults, the router can raise the lane above the keyword lane but cannot lower it. A router lane below the keyword lane is a router downgrade. It is logged in shadow, and it acts only when `router-downgrade` is `block`.

The route line records which part set the lane, as `lane_source`: keyword, router or abstention. It also records the rule version, 8.

A failed call stops the route. When the reply names an error, or answers no question usably, route fails and no other model sets the lane. When Decision-1.1 leaves one question unusable, the local model answers that question, and a reason line says so. Backend `md1` without an endpoint is a configuration error.

Two backends need no service. Backend `local` is a multinomial logistic regression over word n-grams of the issue text, trained on `router/data/routing_train.jsonl`. Backend `rule` is the keyword rule alone, with no model. It is the lean factory's router.

The router ignores `lane:` and `type:` labels on the issue, because route posts its own answers there.

The code graph and the ontology are not part of routing. They feed the ontology brief and the impact list that agents get, and the `ontofactory check` rules that verify runs.

## Proof lane and test lane

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/lanes-dark.svg">
    <img src="assets/lanes-light.svg" alt="The three lanes. Test: a short plan and tests. Proof: decision cards, a spec and a proof. Human: a person decides first." width="100%">
  </picture>
</p>

In a Python-only checkout, the proof lane follows Proof-Driven Development (PDD) as GitHub Next and Microsoft Research describe it for PDD Kit:

1. Plan writes `intent.md` (requirements R1 to Rn and an intent map), `decision-cards.md`, `contracts.py` (the executable spec) and `build-plan.md`. A separate agent call writes the trusted-boundary tests and smoke scenarios that the spec names. `checks.json` freezes their digests.
2. Decide waits until every card has an answer and an approver, then writes the spec hash to `approved.sha256`.
3. Implement writes the code. Verify proves the spec, runs the mutation check, the trusted-boundary tests and the repository tests.

The test lane is for ordinary changes. Plan writes `intent.md` and `build-plan.md` only. Decide is skipped. Verify runs the repository tests, and the receipt says that no proof was attempted.

A test-lane agent can move an item to the proof lane. When the plan_test or implement_test agent replies `RESULT: needs proof lane`, plan starts again in the proof lane.

| PDD Kit | ontofactory's Python proof lane |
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

## Verification

In a Python-only checkout, verify runs these checks across the test and proof lanes:

- Test integrity. Verify refuses a branch that deletes test files, removes `test_` functions or adds skip or expected-failure markers (`lifecycle/integrity.py`). It also refuses a branch that lowers the assertion count of a function in a base test file, or that changes a `conftest.py` or a pytest setting. Any change to a pytest setting, and the removal of an obsolete test or an assertion, is a decision for a person.
- A test that fails on the base. Verify runs each test that the branch adds or changes, one at a time. It runs each test at the head, then at the base with the branch's test files laid over it. The receipt names the first test that fails at the base. Without one, the fix agent is told to write one.
- Frozen checks, in the proof lane. A frozen check that loses a function or an assertion, or gains a skip marker, is refused. Any other change goes to a reviewer agent that can change nothing. Only `RESULT: same strength` accepts it.
- `ontofactory check`. Seven rules run over the code graph, the ontology and the diff (see [check](commands.md#check)). In `shadow` mode, the default, a rule only logs. In `block` mode a rule that fires fails verify and hands its findings to the fix agent. R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane instead.
- A diff review. When no check rule in `block` mode fires, a separate agent that can change nothing reviews the change. It gets the issue title and the diff, without `specs/<item-id>/` or the paths under `[tests] heldout_paths`. It gets no ontology brief and no impact list. In `shadow` mode, the default, the verdict is only logged. The review is an agent call in `shadow` mode too. Its cost counts toward the 60 USD that an item may spend. In `block` mode a fail verdict hands the findings to the fix agent, and a review with no verdict fails verify for a person. No review runs when `[rules] review-diff` is `off` (see [rules](configuration.md#rules)).

The receipt also lists each requirement that an answered decision card may have rewritten, for the issue author to accept.

Verify runs the tests with three `[tests]` commands. `command` runs the repository tests, `trusted_command` runs one test alone, and `reset_command` resets the test environment around a run at the base. When `command` or `trusted_command` is empty, verify runs this interpreter's pytest, with the same flags for both. In cell mode, a fourth command, `heldout_command`, runs held-out tests once after the fix loop passes, and no agent runs it ([configuration](configuration.md)). At its end, verify fails for a person when HEAD is not the commit that its checks read, for example because that command committed.

An implement, implement_test or fix agent can run one of the first three commands inside its own call only when the command starts with `python -m pytest` or `pytest`. Its Bash rules allow no other test command. So the agent can run the defaults. On the host, verify runs the defaults with the factory's own Python, but the agent's `python` comes from PATH and can be another interpreter. The agent cannot run a script such as `bash sandbox/test-app.sh`, which the Larkspur sandbox uses for all three. The three prompts name the command that verify runs for the repository tests. They say when the agent cannot run it, and when the agent's Python can differ from verify's. With `[engine] cell` on, the agent runs it in the agent cell, whose Python has only pytest and its dependencies.

## Evidence labels

For Bend, `bend-proved` covers the named source function and its approved laws, domain and assumptions. `runtime-tested` means the requirement depends on a test, even if it also maps to an accepted law. Compilation is trusted; the proof does not cover the Python adapter, binary or deployment. The [native receipt](bend-manifest.md#read-a-receipt-or-replay-a-decision) identifies the tested executable and separates those test results from the proof.

Python receipts keep their existing labels:

| Label | Meaning |
| --- | --- |
| proved | Every input in the declared finite domain was checked, and the target answered the same way twice for each. The proof covers only that domain, only inputs that pass `requires()`, and only a deterministic, pure target. |
| checked | Hypothesis, random sampling or a CrossHair search found no counterexample. This is not a proof, even when CrossHair explored every path. |
| trusted | An assumed contract at a boundary the factory does not verify, such as `frappe.get_roles`, paired with a named test that passed. |
| uncovered | No evidence. A clause whose tool is missing (`unavailable`) lands here. |
| refuted | A counterexample, a clause that raised, or a failing trusted test. |

A requirement takes the weakest label of the clauses and trusted entries its intent map names: refuted, then uncovered, trusted, checked, proved. A green receipt on a wrong spec is worse than no receipt. That is why decide comes before implement.

## The factory log

`factory-runs/attempts.jsonl` gets one JSON line for each stage attempt, route decision, agent call, human action, push, CI round and end of an item. The runner only appends to it. Each line holds the sha256 of the line before it and the ontofactory commit the runner started from. Before the next stage starts, the runner posts each line's sha256 as an `ontofactory/log/<item-id>` commit status.

`factory-runs/lifecycle.json` keeps only the latest record of each stage. Count rework from the log, not from lifecycle.json. The log, `lifecycle.json` and the raw agent events under `factory-runs/events/` stay out of commits. [DESIGN.md](DESIGN.md#the-factory-log) lists what each kind of line records.

## The engine

The agents run headless in Claude Code 2.1.295, the build whose sha256 `engine/claude.py` pins. They run on the Microsoft Foundry deployment that `[engine] model` names, such as `claude-opus-5`, or on the deployment that [`[engine] models`](configuration.md) names for their role. Claude Code signs in through the operator's `az login`, with no API key.

Each call is fenced:

- Claude Code runs with `--restricted`, `--safe-mode`, `--strict-mcp-config` and manual permission mode with prompts off.
- The call gets only the tools its stage needs. Reviewers get no shell. On the Python path, planners may run `python -P -m py_compile`; implement and fix may run pytest and `python -m py_compile`. They get no linter, because no factory check runs one. Bend authors get file tools, not a shell or the verifier.
- `git`, `gh`, `docker`, `curl` and `wget` are always denied.
- The child environment is an allowlist with no credential variable.
- A call may spend 10 USD and an item 60 USD, by Claude Code's own estimates.

The engine refuses to start when:

- an API key, token or gateway variable is set;
- the binary is not the pinned build;
- managed settings would apply;
- az's default account is in another tenant than `ONTOFACTORY_ENGINE_TENANT`.

Five events stop the run. Three are about what one call left: it has no complete accounting record, its events hold a credential shape, or its events hold a role token of the [local Gitea server](configuration.md#the-local-gitea-server). The fourth is a call at whose end the operator's file of token digests is missing or gives no digest while `[crew] repository` is set. The fifth is a change to a file that the [git guard](DESIGN.md#agent-fences) watches. These files tell git which config and hooks to use, such as `.git/config`, `.git/hooks/` and a `.git` file. In a linked worktree they include the main clone's `.git/config` and `.git/hooks/`. In the [agent cell](DESIGN.md#where-agent-written-code-runs), a change to any other file under `.git` also stops the run. The cell works on a copy that has no `.git`, so such a change did not come through the cell. Nothing such a call changed is committed.

The runner fences paths too. Python planning agents draft under `specs/<item-id>/`; the checks author writes the named checks. Implement and fix may change nothing under `specs/` (except to append a card to their own item's `decision-cards.md`), `.ontofactory/`, `.claude/`, `.github/`, `.gitea/`, `.gitattributes`, `.gitmodules`, `factory-runs/`, `[project] protected_paths` or `[tests] heldout_paths`. Bend writers are further limited to their declared files. A stage that changes anything else fails, and the runner restores those paths. Only a person answers a card: the runner empties any answer or approver an agent writes on a new card. The runner's own git never runs repository hooks. `gh` makes the GitHub API calls; git pushes and pulls.

## Limits

- Python verification is exhaustive or checked. A requirement is proved only when its domains are finite and their product is at most 2,000,000 inputs. Anything larger is checked at best. Verus proves Rust crates only, so no Python spec gets a Verus proof.
- The Python verifier imports the target into its own process, so its labels assume that the code under test does not tamper with the verifier. The proof runs in a separate `python -I` process whose working folder is outside the repository. In the Python prove cell, the host's own results of the trusted tests replace what the cell reports about them. The clause verdicts and the receipt counts are still what the cell's process printed.
- A trusted-boundary test counts as trusted only when its run reports at least one test, every test passed, and the command exited 0. A skip, an xfail or an empty collection is not a pass. A custom command whose output has no pytest or unittest summary is judged by its exit code alone.
- On the Python path without `[engine] cell`, agents run as the operator's user. Issue text reaches them only as quoted data. A test is still code, so an implement or fix agent that follows an injected instruction can run code on the host. With `[engine] cell` on, agent calls and prove run in containers, but the repository's own commands decide where the tests, the ci stage, deploy and smoke run. A test command that runs pytest on the host, or no test command, still runs agent-written code as the operator ([DESIGN.md, "Where agent-written code runs"](DESIGN.md#where-agent-written-code-runs)).
- The path guard sees what git sees, and ignored files only under `[project] protected_paths` and `[tests] heldout_paths`. With `[engine] cell` on, an agent call cannot plant or change an ignored file anywhere, because the cell's copy holds none and new ones are dropped. Under `[tests] heldout_paths`, a new one also fails the stage. It cannot change a `.gitignore` either.
- `[rules]` has a soft block mode only: a block rule stops the push. A hard mode, where merge also waits for a person, is not built.
- Approvals in the Larkspur sandbox are simulated. The approve stage records `sandbox-operator (simulated Larkspur approver)` and comments on the pull request that the approval is simulated, not a review by a real person. The receipt says that approvals in the sandbox are simulated.
- An item routed before the factory log began has no route line. Restart it from intake (`--restart-from intake`) before it can resume.
- The control experiment for the brief, against random concepts at the same token budget, has not run. `metrics` reports it as not run.
