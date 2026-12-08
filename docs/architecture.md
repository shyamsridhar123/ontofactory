# Architecture in plain words

The sketch shows the Python path in the Larkspur sandbox. It is not a promise that every issue merges or deploys. For an enrolled component, see [the Bend path](#the-bend-path) and the [stage-by-stage comparison](how-it-works.md#stages).

![A notebook sketch in 12 numbered steps. A boss writes a to-do note with a green GO label. A door guard checks it. A road picker sends it down an easy, a careful or an ask-the-boss road. Robots make a plan. A builder robot writes code in a locked room, and its only phone line goes through a money meter to an AI cloud. Checker robots test the work. The work goes into a box with a receipt, gets the factory's own stamp, and joins the main code. It goes into the store, a robot tries it, and an undo button puts back the last good version if the try fails. A side panel shows the factory rules: an alarm clock, a STOP sign, a piggy bank, a diary and two maps. A bottom row shows where things live: the operator's computer, GitHub and the Microsoft cloud.](assets/architecture-sketch.png)

## The two repositories

| Repository | What it is |
| --- | --- |
| ontofactory | The Python factory. Claude Code agents plan and implement changes. The runner decides which checks and delivery stages an item can enter. |
| [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp) | The test bed. It is an ERPNext v16.61.0 app for Larkspur Field Supply Co., a fictitious wholesaler of irrigation supplies. Its sandbox runs in Docker. |

## One issue, step by step

This table follows Larkspur's Python configuration. The sketch column gives the matching step.

| Stage | What happens | Sketch |
| --- | --- | --- |
| intake | With `[intake] allow` set, as in larkspur-erp, takes the issue only when it has the `factory:go` label, and an allowed login opened it and added the label. | 1, 2 |
| route | Picks a lane from the issue text alone, never from the code. Microsoft Decision-1.1 answers, and a keyword rule sets the minimum lane. | 3 |
| plan | Agents write the requirements and a build plan. In the proof lane, they also write decision cards, an executable spec and frozen checks. | 4 |
| decide | In the proof lane only, waits until a person answers every decision card. Then it freezes the spec. | 4 |
| implement | An agent writes the code on the branch `factory/<item-id>`. | 5 |
| verify | Runs the tests, the proof and the seven check rules. A fix agent gets up to three tries by default. A branch that weakens the tests stops for a person. | 6 |
| pr | Opens a pull request. The pull request body holds the receipt. | 7 |
| ci | With [`[ci] command`](configuration.md) set, as in larkspur-erp, runs that command on a clean checkout. The factory's GitHub App posts the result as the `factory-ci` check run. | 8 |
| approve | Records Larkspur's configured simulated approver. This is not a human review. | 9 |
| merge | Squash-merges the pull request at the verified head. | 9 |
| deploy | Runs the deploy command, `bash sandbox/deploy.sh` in larkspur-erp. | 10 |
| smoke | Runs the smoke command. When smoke fails, the last good release goes back. | 11, 12 |

Route picks one of three lanes. The test lane is for an ordinary change. The proof lane is for money, pricing, approvals or permissions logic. It adds the decision cards, the spec and the proof. The human lane is for a change that a person must decide first, so the factory stops after route. A stage that waits for a person, or fails, stops the run, and the next run starts again at that stage.

## The Bend path

The factory still runs in Python. In the [discount example](../examples/bend_discount/), only the policy is implemented in Bend; the Python adapter calls a compiled Linux/amd64 executable. Three parties have different jobs:

| Who | Responsibility |
| --- | --- |
| Authors in the agent cell | Draft the plan and laws, then write the declared code and proof after approval. An agent's success message is not evidence. |
| Human law approver | Reviews the requirements, subject, assumptions, cards and frozen tests. Approves the two exact digests outside the application checkout. |
| Independent verifier | Reads committed inputs, checks the laws using the pinned kernel, builds the CPU executable and tests it through the adapter. The protected host record, not a file supplied by the author, backs the receipt. |

Verification does not deploy. Without [operator release authorization](bend-release.md), the item waits at PR. With it, CI must check the actual pushed head and a real eligible human must review it. Only the matching merge can activate the CI-retained bundle at the named disposable destination. Local scripted delivery exercises these checks; it does not demonstrate hosted acceptance. See the [evaluation protocol and evidence](evaluations/).

## The parts of ontofactory

| Part | Code | What it does |
| --- | --- | --- |
| Runner | `lifecycle/runner.py` | Moves each item through the stages. |
| Router | `router/` | Answers three questions about the issue: the work type, the lane, and whether the change touches money or access. larkspur-erp uses Decision-1.1. Two backends need no service: a small local model and the keyword rule. |
| Engine | `engine/claude.py` | Runs Claude Code 2.1.295 headless on a Microsoft Foundry deployment. Each call gets only the tools that its stage needs. A call may spend 10 USD and an item 60 USD. |
| Code graph and ontology | `ontology/`, `adapters/` | Two maps of the app. The code graph maps the code. The ontology maps the entities, fields, roles, lifecycle events and requirements. Every agent gets a brief from the ontology, and the seven check rules read both maps. |
| PDD | `pdd/`, `lifecycle/bend_gate.py` | Python contracts use finite-domain or search-based checks. Enrolled components require a native kernel verdict and application tests; the two paths have [different evidence labels](how-it-works.md#evidence-labels). |
| Factory log | `factory-runs/attempts.jsonl` | One line for each stage attempt, route decision, agent call, human action, push and CI round. Each line holds the sha256 of the line before it. `ontofactory replay` recomputes the decision lines from the log. |

## Guards for runs with no person

These guards apply to the scheduled Python sandbox shown in the sketch. [DESIGN.md](DESIGN.md#guards-for-runs-with-no-person) gives the details.

| Guard | What it prevents |
| --- | --- |
| Intake filter | An issue from a stranger that reaches the agents. The repositories are public, so anyone can open an issue. |
| [Agent cell](DESIGN.md#where-agent-written-code-runs) | An agent call that reaches the operator's files, keys or the internet. Each call runs in a Linux container on a copy of the checkout, with no `.git` and no credential. |
| Model gateway | Calls to anything except the allowed model deployments. The gateway is the agent cell's only route out. With [`[engine] usd_per_mtok`](configuration.md) set, it meters each reply, and it refuses calls at the day cap plus 10 USD. |
| Prove cell | Agent-written spec code that runs on the host during prove. The prove cell has no network and no credential. |
| Check cell, GitHub App and ruleset | A merge without the factory's own test result. Only a GitHub App can post a check run, and the default branch requires `factory-ci` from the factory's App. |
| [Shift](commands.md#shift), STOP and day cap | A run that nobody can stop. Task Scheduler starts one pass every 30 minutes. The [STOP file](configuration.md#operator-files) stops a run before its next stage and refuses each agent call. The day cap refuses agent calls once the UTC day's calls cost [`[engine] day_cap_usd`](configuration.md). |
| Release guard | A broken release that stays up. When smoke fails, the last good release goes back, and smoke runs on it. |

## larkspur-erp

| Path | What it is |
| --- | --- |
| `larkspur/` | The Frappe app: Larkspur's changes on top of ERPNext. |
| `sandbox/` | The Docker Compose sandbox, with `up.sh`, `deploy.sh`, `test-app.sh` and `smoke.sh`. |
| `docs/policy/` | The firm's written policies. A person answers decision cards from them. |
| `specs/` | The PDD files for each work item. LFS-1 is the proof-lane example. |
| `tests/smoke/` | The smoke scenarios that run after each deploy. |
| `.ontofactory/config.toml` | The factory's settings for this repository. |
| `.ontofactory/vendor/` | The pinned ontofactory wheel that the `Factory verify` workflow installs. |
| `.github/workflows/` | `ci.yml` runs the app's tests on a real site. `factory-verify.yml` uses the Python `prove --ci` path. Its Python-only options are not a Bend CI recipe. `linter.yml` runs the linters. |

## Where each part runs

| Place | What runs there |
| --- | --- |
| The operator's Windows machine | The runner. Docker Desktop runs the agent cell, the prove cell, the model gateway, the test and smoke containers, and the larkspur-erp sandbox. Task Scheduler starts the shift. |
| GitHub | The issues, the pull requests, the `factory-ci` check runs, the ruleset on larkspur-erp's default branch, and the Actions workflows. |
| Azure | The Claude model that `[engine] model` names on Microsoft Foundry, such as `claude-opus-5`, for the agents. Microsoft Decision-1.1 for routing. |

## Status and limits on 2026-12-06

These observations describe the Larkspur Python sandbox, not a Bend release.

- ontofactory is at version 0.2.0. Earlier builds took three items in the larkspur-erp sandbox through to smoke. No item has run since the shift and its guards were added.
- Approvals in the larkspur-erp sandbox are simulated.
- The larkspur-erp test and smoke containers can reach services on the host's loopback.
- Agent code in the [prove cell](DESIGN.md#where-agent-written-code-runs) can still change the clause verdicts that the cell reports.
- A rollback does not undo a migration that the failed release ran.
- On the default Python path, a finite-domain proof covers only the declared inputs.

## Change the sketch

The source of the sketch is [assets/architecture-sketch.html](assets/architecture-sketch.html).

1. Edit `assets/architecture-sketch.html`.
2. Export it with Microsoft Edge in headless mode. Give both paths in full: with relative paths, the export wrote no file.

```text
msedge.exe --headless=new --disable-gpu --hide-scrollbars --no-first-run --user-data-dir=<empty folder> --force-device-scale-factor=2 --window-size=1500,1915 --virtual-time-budget=3000 --screenshot=<full path>\architecture-sketch.png file:///<full path>/architecture-sketch.html
```

The window is 1,915 pixels high because the page is that high at 1,500 pixels wide. If an edit changes the height, change the second number.
