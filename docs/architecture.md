# Architecture in plain words

The sketch shows the factory's twelve-step flow. Its green notes follow the enrolled Bend discount reference pilot through verification and release. The factory still runs in Python; Larkspur remains the separate Python test bed. A wait or failure stops the run. This is not a promise that every issue merges or deploys. See [the Bend path](#the-bend-path) and the [stage-by-stage comparison](how-it-works.md#stages).

![Notebook-style architecture guide with twelve numbered steps. For Bend-enrolled work, a human approves the exact laws and frozen checks before agents write the component and proof. An independent kernel checks laws about the actual Bend function, then application tests exercise the Python adapter and compiled executable. A protected receipt binds the checked work. CI rechecks the pushed head, an eligible human reviews it, and only the retained CI bundle can be deployed after a matching merge. Smoke failures trigger recovery. A close-up explains why a valid proof cannot catch a broken Python caller by itself. The evidence note distinguishes local scripted acceptance from a live pilot release.](assets/architecture-sketch.png)

## The two repositories

| Repository | What it is |
| --- | --- |
| ontofactory | The Python factory. Claude Code agents plan and implement changes. The runner decides which checks and delivery stages an item can enter. |
| [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp) | The test bed. It is an ERPNext v16.61.0 app for Larkspur Field Supply Co., a fictitious wholesaler of irrigation supplies. Its sandbox runs in Docker. |

## One issue, step by step

Both paths use the same lifecycle. The Python column describes Larkspur's sandbox configuration; the Bend column describes the discount reference pilot. The sketch column gives the matching step. [Frappe qualification](bend-frappe.md) checks a receipt head the operator has already published in a PR. It stops at CI unless the operator also authorizes a [first upgrade of a private cold site](bend-frappe.md#first-upgrade-of-a-private-cold-site).

| Stage | Larkspur Python path | Bend discount reference pilot | Sketch |
| --- | --- | --- | --- |
| intake | Requires `factory:go` and an allowed issue author and labeler. | Uses the same configured intake filter. | 1, 2 |
| route | Uses issue text, Decision-1.1 and a keyword floor to pick a lane, not the code. | Uses the same router; routing cannot waive enrollment. | 3 |
| plan | Writes requirements and a build plan; the proof lane adds cards, contracts and frozen checks. | Drafts the manifest, laws and cards; separate roles review the plan and write boundary tests. | 4 |
| decide | The proof lane waits for answered cards, then freezes the spec. The test lane skips this stage. | Requires answered cards and a person's approval of both law and frozen-spec digests in protected state. | 4 |
| implement | Writes code on `factory/<item-id>`. | Separate calls write the declared component/glue and proof without changing approved laws. | 5 |
| verify | Runs tests, proof-lane checks, the seven check rules and a diff review, with bounded fixes and test-integrity checks. | Checks source proofs, compiles the CPU artifact, runs application and regression tests, and requires a fail-to-pass test before issuing a receipt. | 6 |
| pr | Opens a PR whose body holds the receipt. | Waits without operator release authorization; otherwise pushes the exact receipt commit. | 7 |
| ci | Runs the configured clean-checkout command; the App posts `factory-ci`. | Fetches and independently checks the pushed head, retains the tested bundle and posts the App's `ontofactory-bend-ci` check. | 8 |
| approve | Records a simulated approver, not a human review. | Requires a current, eligible human review of the exact PR head. | 9 |
| merge | Squash-merges at the verified head. | Rechecks the review, App check and [branch policy](bend-release.md#branch-policy), then requires the squash's parent and entire tree to match CI. | 9 |
| deploy | Runs `bash sandbox/deploy.sh`. | Requires the remote branch still to name the matching merge; activates only CI-retained bytes at the authorized disposable destination. | 10 |
| smoke | Runs the smoke command and restores the last good release on failure. | Tests the deployed adapter/executable offline; on failure, attempts to restore and retest the last good bundle, or leaves nothing active without one. | 11, 12 |

Route picks one of three lanes: test for ordinary changes, proof for money or access logic, and human for a decision that must come first. A human-lane item stops after route. [Bend enrollment](configuration.md#bend-enrollment-and-backout) is a separate obligation: an enrolled item cannot skip native verification by changing its lane or deleting its manifest. A wait or failure stops the run. On resume, Bend rechecks its approval and evidence rather than trusting a previous success message.

## The Bend path

The factory still runs in Python. In the [discount example](../examples/bend_discount/), the policy and its IO entry are implemented in Bend; the Python adapter calls a compiled Linux/amd64 executable. This does not translate or prove arbitrary Python code. The current release pilot supports that discount interface and a disposable local destination, not arbitrary cloud deployments. Three parties have different jobs:

| Who | Responsibility |
| --- | --- |
| Authors in the agent cell | Draft the plan and laws, then write the declared code and proof after approval. An agent's success message is not evidence. |
| Human law approver | Reviews the requirements, subject, assumptions, cards and frozen tests. Approves the two exact digests outside the application checkout. |
| Independent verifier | Reads committed inputs, checks the laws using the pinned kernel, builds the CPU executable and tests it through the adapter. The protected host record, not a file supplied by the author, backs the receipt. |

### Two checks, different claims

1. **Check the source proof.** The approved `LAWS.bend` names the actual Bend function. The pinned BendTT kernel, built from Bend's `bendtt.lean`, checks `PROOF.bend` against those laws using committed inputs. A missing checker or unfinished proof cannot fall back to a passing Python check.
2. **Check the running application.** Compile the accepted source with the pinned compiler, then run frozen boundary tests and repository tests against the Python adapter and exact executable. At least one new or changed test must fail on the previous product and pass on the candidate.

Both must pass. In the local acceptance campaign, reversing the Python caller's answer left the Bend proof valid, but the application gate caught the error and blocked release. The receipt separates `bend-proved` laws from `runtime-tested` requirements and binds the source, approvals, toolchain and executable to protected evidence. Compilation is trusted; the source theorem does not prove the adapter, binary or deployment correct.

Verification does not deploy. Without [operator release authorization](bend-release.md), the item waits at PR. With it, CI must check the actual pushed head and a real eligible human must review it. Only the matching merge can activate the CI-retained bundle at the named disposable destination. Local scripted delivery exercises these checks; it does not demonstrate hosted acceptance. See the [evaluation protocol and evidence](evaluations/).

**Evidence as of December 8, 2026:** The Bend integration merged in [PR #26](https://github.com/shyamsridhar123/ontofactory/pull/26) on December 8, 2026. That factory-code merge is not a Bend target release. The [local acceptance report](evaluations/2026-12-08-bend-pdd-local-acceptance.md) records all twelve stages and rollback with real Git, Bend, compiled code and local recovery, but scripted authorship, GitHub and external review. It does not establish live authoring with measured cost, independent human review or a hosted pilot release through smoke. This supports a limited pilot, not production sign-off.

The [attribution record](../ATTRIBUTION.md#bend) distinguishes Bend's upstream language, compiler and kernel from ontofactory's integration, and identifies the Lean/Bun toolchain and adapted proof fixture.

### The SHA-256 register

The register is the existing per-item SQLite evidence ledger in `~/.ontofactory/bend-state/`, outside the application checkout. Use the fingerprint for the question you need to answer: approval and execution cover different inputs. The reference values come from the operator's ledger, not from the candidate's copy of `receipt.json`.

| What do you want to match? | Where to look in the Bend receipt |
| --- | --- |
| The approved laws and the normalized spec freeze, including the boundary checks | `gate.approval_sha256` and `gate.spec_sha256`, respectively |
| The exact committed bytes of the declared source, proof and boundary tests that ran | `gate.snapshot_sha256` |
| The checker/compiler used | `gate.toolchain_sha256` |
| The kernel verdict and the application test record | `gate.kernel_sha256` and `gate_sha256` |
| The compiled executable the application tests ran | `gate.binary_sha256` |

For an enrolled item with a successful check, `ontofactory receipt ITEM --repo TARGET` renders these values without rerunning the proof. `gate.revision` identifies the tested Git commit; it is not the executable's SHA-256. During release, the factory App puts the **separate CI evidence digest** in the check run's `external_id` on the pushed PR head. That gives the operator a GitHub record to match against the ledger. Neither a hash nor a copy of the receipt is a portable digital signature. See the [receipt contract](bend-manifest.md#read-a-receipt-or-replay-a-decision) and [release checks](bend-release.md#what-each-stage-checks).

## The parts of ontofactory

| Part | Code | What it does |
| --- | --- | --- |
| Runner | `lifecycle/runner.py` | Moves each item through the stages. |
| Router | `router/` | Answers three questions about the issue: the work type, the lane, and whether the change touches money or access. larkspur-erp uses Decision-1.1. Two backends need no service: a small local model and the keyword rule. |
| Engine | `engine/claude.py` | Runs Claude Code 2.1.295 headless on a Microsoft Foundry deployment. Each call gets only the tools that its stage needs. A call may spend 10 USD and an item 60 USD. |
| Code graph and ontology | `ontology/`, `adapters/` | Two maps of the app. The code graph maps the code. The ontology maps the entities, fields, roles, lifecycle events and requirements. Every agent but the [diff reviewer](how-it-works.md#verification) gets a brief from the ontology, and the seven check rules read both maps. |
| Python PDD | `pdd/verify.py`, `pdd/receipt.py` | Contracts use finite-domain or search-based checks and retain the Python [evidence labels](how-it-works.md#evidence-labels). |
| Bend authoring and approval | `lifecycle/bend_agents.py`, `lifecycle/bend_workflow.py`, `lifecycle/bend_state.py` | Separates authors from human approvals, persists bounded repairs and records protected evidence outside the checkout. |
| Bend verification and runtime | `pdd/bend.py`, `pdd/bend_cell.py`, `pdd/bend_build.py`, `pdd/bend_app_tests.py`, `lifecycle/bend_gate.py` | Checks the committed subject with the independent kernel, binds the compiled executable and runs isolated application tests. |
| Bend receipt and delivery | `lifecycle/bend_receipt.py`, `lifecycle/bend_release.py`, `lifecycle/bend_deploy.py` | Authenticates receipts against host state, rechecks the remote head and human review, and deploys or recovers the retained bundle. |
| Factory log | `factory-runs/attempts.jsonl` | One line for each stage attempt, route decision, agent call, human action, push and CI round. Each line holds the sha256 of the line before it. `ontofactory replay` recomputes the decision lines from the log. |

## Guards for runs with no person

These baseline guards apply to the scheduled Python sandbox. [DESIGN.md](DESIGN.md#guards-for-runs-with-no-person) gives the details. They do not replace the human approvals or release checks on the Bend path.

| Guard | What it prevents |
| --- | --- |
| Intake filter | An issue from a stranger that reaches the agents. The repositories are public, so anyone can open an issue. |
| [Agent cell](DESIGN.md#where-agent-written-code-runs) | An agent call that reaches the operator's files, keys or the internet. Each call runs in a Linux container on a copy of the checkout, with no `.git` and no credential. |
| Model gateway | Calls to anything except the allowed model deployments. The gateway is the agent cell's only route out. With [`[engine] usd_per_mtok`](configuration.md) set, it meters each reply, and it refuses calls at the day cap plus 10 USD. |
| Prove cell | Agent-written spec code that runs on the host during prove. The prove cell has no network and no credential. |
| Check cell, GitHub App and ruleset | A merge without the factory's own test result. Only a GitHub App can post a check run, and the default branch requires `factory-ci` from the factory's App. |
| [Shift](commands.md#shift), STOP and day cap | A run that nobody can stop. Task Scheduler starts one pass every 30 minutes. The [STOP file](configuration.md#operator-files) stops a run before its next stage and refuses each agent call. The day cap refuses agent calls once the UTC day's calls cost [`[engine] day_cap_usd`](configuration.md). |
| Release guard | A broken release that stays up. When smoke fails, the last good release goes back, and smoke runs on it. |

The discount pilot's checker, compiler, application-test and smoke cells use pinned images without network access or credentials. Frappe's Bench tests instead use a private internal network to reach disposable MariaDB and Redis services; its Python adapter tests still run offline. The candidate cannot choose the checker or substitute host-side test, deploy or smoke commands. Operator-owned enrollment, approvals, evidence and release policy stay outside the authoring workspace. See the [manifest contract](bend-manifest.md) and [release runbook](bend-release.md) for the exact checks.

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
| The operator's Windows machine | The Python runner. Docker Desktop runs the agent cell, model gateway and Linux containers. Larkspur has its Python prove/test/smoke cells; Bend uses separate checker/compiler and application-test/smoke cells. Task Scheduler starts the configured shift. |
| Operator-owned local storage | Bend enrollment, approval/evidence ledgers and release policy under `~/.ontofactory/`, outside candidate reach. The authorized disposable deployment directory retains the executable, adapter and recovery state. |
| GitHub | Issues, PRs, reviews, branch protection and App checks: `factory-ci` for the configured Python path, `ontofactory-bend-ci` for enrolled target releases. The factory's own `bend-regression` Actions job is a separate regression check, not release authorization. |
| Azure | The Claude model that `[engine] model` names on Microsoft Foundry, such as `claude-opus-5`, for the agents, or the model that `[engine] models` names for an agent role. Microsoft Decision-1.1 for routing. |

## Status and limits on 2026-12-06

These observations describe the Larkspur Python sandbox, not a Bend release.

- ontofactory is at version 0.2.0. Earlier builds took three items in the larkspur-erp sandbox through to smoke. No item has run since the shift and its guards were added.
- Approvals in the larkspur-erp sandbox are simulated.
- The larkspur-erp test and smoke containers can reach services on the host's loopback.
- Agent code in the [Python prove cell](DESIGN.md#where-agent-written-code-runs) can still change the clause verdicts that the cell reports. Bend uses a separate kernel and protected host evidence; this does not repair the Python path.
- A rollback does not undo a migration that the failed release ran.
- On the default Python path, a finite-domain proof covers only the declared inputs.

## Change the sketch

The source of the sketch is [assets/architecture-sketch.html](assets/architecture-sketch.html).

1. Edit `assets/architecture-sketch.html`.
2. Export it with Microsoft Edge in headless mode. Give both paths in full: with relative paths, the export wrote no file.

```text
msedge.exe --headless=new --disable-gpu --hide-scrollbars --no-first-run --user-data-dir=<empty folder> --force-device-scale-factor=2 --window-size=1500,2878 --virtual-time-budget=3000 --screenshot=<full path>\architecture-sketch.png file:///<full path>/architecture-sketch.html
```

The current page is 2,878 CSS pixels high at 1,500 pixels wide, producing a 3,000 × 5,756 pixel image at 2× scale. Re-measure the full page after an edit and adjust the height so the export does not crop the bottom. The HTML also stacks the numbered cards in reading order on narrow screens.
