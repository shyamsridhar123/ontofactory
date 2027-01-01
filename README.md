<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img src="docs/assets/hero-light.svg" alt="A rubber hose cartoon of a factory floor. A paper note with a GO tag drops onto a conveyor belt and pulls the light chain, and the room goes dark. Through the night the belt carries it past a signpost that points it to the test lane, three tin robots marked plan, build and check, and a stamping press. A lamp comes on over each station as the note arrives, and the press stamps a check mark on it. A STOP switch hangs on the wall." width="100%">
  </picture>
</p>

<h1 align="center">ontofactory</h1>

<h3 align="center">Lights out. Keep the receipts.</h3>

<p align="center">
  An experimental Python software factory for enterprise apps, built for the night shift. The router picks a lane from the issue text: tests for an ordinary change, an executable spec for finance and policy logic, or a human decision first. Explicitly enrolled components use Bend source proofs plus application tests. In a configured Python sandbox, a scheduled shift can take an eligible <code>factory:go</code> issue through merge, deployment and smoke tests. Bend-enrolled work requires separate human approvals and release authorization.
</p>

<p align="center">
  Claude Code agents write the plan, the code and the fixes, with Claude models deployed in Microsoft Foundry. Turn on the guards, and each agent call runs sealed in a container whose only way out is a metered model gateway, the factory's own GitHub App posts the CI verdict, and a failed smoke test brings back the last good release. One STOP file halts the line.
</p>

<p align="center">
  <a href="docs/configuration.md#adapters"><img src="https://img.shields.io/badge/Django-2E5DAA" alt="Django"></a>
  <a href="#the-ontology"><img src="https://img.shields.io/badge/Ontology-2E5DAA" alt="Ontology"></a>
  <a href="docs/DESIGN.md#rdf-export"><img src="https://img.shields.io/badge/RDF-2E5DAA" alt="RDF"></a>
  <a href="docs/DESIGN.md#rdf-export"><img src="https://img.shields.io/badge/OWL-2E5DAA" alt="OWL"></a>
  <a href="docs/DESIGN.md#rdf-export"><img src="https://img.shields.io/badge/SHACL-2E5DAA" alt="SHACL"></a>
  <a href="docs/configuration.md#adapters"><img src="https://img.shields.io/badge/SQL-2E5DAA" alt="SQL"></a>
  <a href="#routing-reads-the-issue-text"><img src="https://img.shields.io/badge/Microsoft--Decision--1.1-2E5DAA" alt="Microsoft-Decision-1.1"></a>
  <a href="docs/how-it-works.md#the-engine"><img src="https://img.shields.io/badge/Microsoft_Foundry-2E5DAA" alt="Microsoft Foundry"></a>
  <a href="#proof-driven-development-for-risky-changes"><img src="https://img.shields.io/badge/Bend_PDD-2E5DAA" alt="Bend Proof-Driven Development"></a>
</p>

<p align="center">
  <b>New:</b>
  <a href="docs/getting-started.md#try-bend-in-a-dedicated-sandbox">Bend proof pilot</a> &middot;
  <a href="docs/evaluations/2026-12-08-bend-pdd-local-acceptance.md">Local acceptance results</a> &middot;
  <a href="#lights-out">Scheduled shifts</a> &middot;
  <a href="docs/DESIGN.md#where-agent-written-code-runs">The agent cell</a>
</p>

<p align="center">
  <a href="docs/getting-started.md">Getting started</a> &middot;
  <a href="docs/architecture.md">Architecture</a> &middot;
  <a href="docs/how-it-works.md">How it works</a> &middot;
  <a href="docs/commands.md">Commands</a>
</p>

<p align="center">
  <a href="docs/assets/rubber-hose-explainer.mp4"><img src="docs/assets/rubber-hose-explainer.avif" alt="One Map, a 92-second rubber hose cartoon with subtitles. A note says that big discounts need a manager's OK. The ontology is a map of the business's records, roles and rules, and the agents read it. A router reads a GitHub issue from Larkspur Field Supply, a fictitious firm, and sends it to the proof lane because it touches money. The factory writes no code until a simulated approver answers its decision card. An executable spec checks the code, and the pull request merges, deploys and passes a smoke test." width="100%"></a>
  <br>
  <sub><b>One Map</b> follows a discount request through the factory. The loop is silent. <a href="docs/assets/rubber-hose-explainer.mp4">Watch with sound</a> (MP4, 1:32, 16 MB).</sub>
</p>

> [!WARNING]
> ontofactory is experimental and is not ready for production use. Its commands, files and settings can change in any version. In a configured Python sandbox, `[approval] approver` can let a shift merge and deploy test-lane work with no person present, and [three gaps](#lights-out) in its guards are still open. Use a sandbox you are authorized to change, not the upstream factory or its author's test bed. The [MIT License](LICENSE) provides no warranty.

## Lights out

`ontofactory shift` is one pass of the factory. `tools/shift_task.py` registers it with Task Scheduler to run every 30 minutes, and each pass moves at most one item on. A shift starts nothing until [`[intake] allow`](docs/configuration.md) and `[engine] day_cap_usd` are set, plus `usd_per_mtok` in the agent cell. On the Python path, a test-lane item can proceed without human approval if `[approval] approver` is set. The larkspur-erp sandbox sets a simulated approver. A proof-lane item waits for a person at decide, and an agent or a check rule can move a test-lane item to the proof lane. A failed stage waits for a person.

| Guard | Setting | What it does |
| --- | --- | --- |
| Intake filter | `[intake] allow` | Takes an issue only when an allowed login opened it and added the `factory:go` label |
| [Agent cell](docs/DESIGN.md#where-agent-written-code-runs) | `[engine] cell` | Runs each agent call in a container with no credential, on a copy of the checkout without `.git` |
| Model gateway | `[engine] cell` | Gives the agent cell its one way out, and passes model calls to the allowed deployments only. With `usd_per_mtok` set, it meters each reply and refuses calls at the day cap plus 10 USD |
| Python prove cell | `[engine] cell` | Runs the Python contract checks with no network and no credential |
| GitHub App | `[project] github_app`, `[ci] command` | Posts the `factory-ci` check run. larkspur-erp's ruleset requires that check from the App |
| Release guard | `[smoke] command`, `[deploy] good_command` and `rollback_command` | Brings back the last good release when smoke fails |
| [STOP](docs/configuration.md#operator-files) and day cap | `~/.ontofactory/STOP`, `[engine] day_cap_usd` | STOP stops a shift, a stage or an agent call before it starts. The day cap refuses agent calls once the UTC day's calls cost that much |

Three gaps are open on that Python sandbox path: the larkspur-erp test and smoke containers can reach services on the host's loopback, agent code in the Python prove cell can still change the clause verdicts that the cell reports, and a rollback does not undo a migration that the failed release ran. Bend uses a separate, pinned kernel check and protected host evidence; it does not repair those Python-path limitations. [Architecture](docs/architecture.md#guards-for-runs-with-no-person) explains each guard.

## How it works

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/pipeline-dark.svg">
    <img src="docs/assets/pipeline-light.svg" alt="The twelve stages in order: intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy and smoke. A human-lane item stops after route. In the Python test lane, decide is skipped." width="100%">
  </picture>
</p>

The lifecycle has [twelve stages](docs/how-it-works.md#stages). A human-lane item stops after route. On the Python path, verify runs tests, adds proof checks in the proof lane, and can send failures to a fix agent. A waiting or failed stage stops the run. A proof or receipt alone never merges or deploys a Bend item.

### Video: Two maps for one discount rule

Who can approve a large discount on a Sales Order? In this example, the router reads the issue and selects the proof lane. The agents then use two maps to plan the change: the **code graph** traces calls between functions, and [the ontology](#the-ontology) identifies the discount fields, approval roles and contracts involved.

<p align="center">
  <a href="docs/assets/ontology-explainer.mp4?raw=true">
    <picture>
      <source type="image/avif" media="(prefers-reduced-motion: no-preference)" srcset="docs/assets/ontology-explainer.avif">
      <img src="docs/assets/ontology-maps.webp" alt="The code graph shows how validate calls apply_rules. The Sales Order ontology lists discount_amount, the Sales Manager role and the contract that governs approval." width="100%">
    </picture>
  </a>
  <br>
  <sub><a href="docs/assets/ontology-explainer.mp4?raw=true">Download the ontology explainer with sound</a> (MP4, 1:30, 27 MB). The inline version is silent and captioned.</sub>
</p>

## What makes it different

### Routing reads the issue text

Microsoft Decision-1.1 reads each issue's title, body and labels, and no code. It answers three questions: the work type, the lane, and whether the change touches money or access. A keyword rule sets the floor, so by default the router can raise a lane but not lower it.

### Proof-Driven Development for risky changes

Python is the default for Proof-Driven Development (PDD): the spec comes before the code, and its receipt distinguishes proved, checked, trusted, uncovered and refuted requirements. Bend is a separate path for explicitly enrolled components, not a rewrite of the factory or a proof of arbitrary Python. Enrollment makes Bend mandatory regardless of the router's lane; a missing checker or deleted manifest cannot select a passing Python fallback.

For an enrolled component:

1. A person reviews the laws about the actual Bend function, the decision cards and frozen checks, then approves both digests outside the application checkout.
2. Isolated agents write the component, Python glue and proof. The pinned BendTT kernel, built from Bend's Lean source, checks the committed proof independently of the authors.
3. The factory compiles the accepted source to a Linux/amd64 CPU executable. Frozen boundary tests and repository tests exercise the application, including a new or changed test that fails on the previous product and passes on the candidate.
4. Protected host evidence backs a receipt. A separately authorized release requires a fresh check of the pushed PR head, an eligible human review and a matching merge before deploying the exact CI-retained bundle to a disposable destination.

The receipt distinguishes `bend-proved` laws from `runtime-tested` requirements. Compilation is trusted; the source proof does not prove the adapter, executable or deployment correct. No GPU is required. Start with [the Bend pilot](docs/getting-started.md#try-bend-in-a-dedicated-sandbox), [the discount example](examples/bend_discount/) and [the release contract](docs/bend-release.md).

### A log you can replay

Each stage attempt, route decision, agent call, human action, push and CI round adds a line to `factory-runs/attempts.jsonl`, and each line holds the sha256 of the line before it. `ontofactory replay` recomputes the decision lines from the log and local files, with no call to GitHub or Decision-1.1, and prints `match` or `MISMATCH` for each line.

## The ontology

ontofactory builds two maps of an app: an AST code graph, and an ontology of its entities, fields, roles, lifecycle events, requirements and contracts. Every agent but the [diff reviewer](docs/how-it-works.md#verification) gets a brief from the ontology, and the seven check rules read both maps and the diff. Adapters for Frappe, Django and SQL read the app's declarations from files, and never run its code. A term that NVIDIA Auto Ontology proposes goes in only after a person certifies it. `ontology export` writes the ontology, its OWL schema or its SHACL shapes as RDF. [Configuration](docs/configuration.md#adapters) covers the adapters, and [DESIGN.md](docs/DESIGN.md#ontology) the schema.

## Quickstart

Try routing a simpler version of the [discount rule from the video](#video-two-maps-for-one-discount-rule). You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/), but not Bend or Docker. `uv sync` installs the Python factory, not the separately provisioned Bend toolchain.

```bash
git clone https://github.com/shyamsridhar123/ontofactory.git
cd ontofactory
uv sync
uv run ontofactory route --backend local \
  "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

The local model needs no service. The output starts like this:

```text
CLI-1: lane proof (set by keyword), work type feature, abstained False, backend local
  work_type: feature (feature 0.70, bug 0.24, chore 0.06, incident 0.00, question 0.00)
  lane: proof (proof 0.77, human 0.20, test 0.03)
  touches_money_or_access: yes (yes 0.96, no 0.04)
```

[Getting started](docs/getting-started.md) goes on to the code graph, the ontology and a full run on the Larkspur sandbox.

## Commands

Every command takes `--repo`, the target repository (default: the current folder). [Commands](docs/commands.md) gives each command's options with an example.

Command | What it does
--- | ---
`index` | Builds the code graph
`ontology build` | Builds the ontology; `ontology stats` and `ontology validate` read the saved file; `ontology migrate` writes a saved version 1 ontology as version 2; `ontology export` writes it as RDF; `ontology shacl` checks it with SHACL, with the `semantica` extra
`catalog dump` | Writes a database's catalog snapshot, which the SQL adapter reads
`infer normalize` | Writes the snapshot of an [Auto Ontology harvest](tools/autoontology/README.md); `infer certify` and `infer reject` record a person's decision on one fact
`brief` | Prints the ontology brief that an agent gets for a text
`route` | Routes an issue text as the factory would
`plan` | Runs intake, route and plan for an item
`run` | Starts or resumes an item, and stops when a stage waits or fails
`shift` | Runs one scheduled pass of the factory
`prove` | Checks an item's spec against the code
`qualify-frappe` | Runs [isolated Frappe checks](docs/bend-frappe.md) and can prepare a [private cold-site baseline](docs/bend-frappe.md#first-upgrade-of-a-private-cold-site) for review; does not enroll or release the application
`restore-frappe` | [Restores a retained synthetic site](docs/bend-frappe.md#recover-after-a-runner-restart) and checks the saved order and files in a fresh offline stack; does not rebuild or deploy
`bend-approval` | Shows an enrolled item's law/spec digests; only an explicit operator approval of both records an approval epoch
`receipt` | Proves a Python item and writes its receipt; for Bend, renders the current protected result without rerunning the verifier
`check` | Runs the seven check rules on the change between two commits
`replay` | Recomputes an item's decision lines from the factory log
`metrics` | Summarizes the run record and the approval lines in the factory log

## Status

ontofactory is experimental. In [two local acceptance runs](docs/evaluations/2026-12-08-bend-pdd-local-acceptance.md), Bend proved a rule over every natural number while the existing Python verifier sampled a bounded range. For a rule with just four Boolean inputs, Python already checked every case. The recommendation is a limited pilot for components actually written in Bend, not a rewrite or a blanket replacement. The [comparison protocol](docs/evaluations/bend-campaign-protocol.md) was fixed before measuring. Live model, human review and sandbox acceptance are still outstanding; the separate [Larkspur Python test bed](https://github.com/shyamsridhar123/larkspur-erp) does not establish them.

## Docs

| Page | Read it to |
| --- | --- |
| [Getting started](docs/getting-started.md) | Install ontofactory, try routing with no service, and choose a Bend pilot or the Larkspur Python sandbox |
| [Architecture in plain words](docs/architecture.md) | Compare the Python and Bend paths, their approval and evidence boundaries, and where each part runs |
| [How it works](docs/how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify, the factory log and the engine |
| [Bend work-item contract](docs/bend-manifest.md) | Define the subject, laws and boundary tests; approve an item; read its protected receipt |
| [Bend release runbook](docs/bend-release.md) | Authorize a disposable destination and follow CI, human review, merge, smoke and recovery |
| [Bend acceptance results](docs/evaluations/2026-12-08-bend-pdd-local-acceptance.md) | Read the measured Python comparison, negative controls and limits of local scripted acceptance |
| [Configuration](docs/configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes, the environment variables, the operator files, such as STOP, and the local Gitea server |
| [Commands](docs/commands.md) | Look up each command's options, with an example, including the scheduled `shift` |
| [Auto Ontology harvest](tools/autoontology/README.md) | Run NVIDIA Auto Ontology on a database, then review what it found |
| [Design](docs/DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, agent cell, guards, factory log and replay |
| [Attribution](ATTRIBUTION.md) | Find the upstream sources, pinned Bend toolchain and third-party notices |

The [docs index](docs/README.md) lists the same pages.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) tells you how to set up a development copy, run the tests and open a pull request.

## License

ontofactory's own code is under the [MIT License](LICENSE). Vendored Auto Ontology code and the external Bend toolchain retain their upstream licenses. [Attribution](ATTRIBUTION.md) records the sources and notices.

## Notice

`src/ontofactory/ontology/autoontology/` holds `models.py` and `rules.py` from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) at commit d5217e0, under the Apache License 2.0 in that folder's `LICENSE`. They are unchanged except for one import line in `rules.py`.

The Bend pilot uses [Bend](https://github.com/bendlang/bend) and its BendTT kernel, with Lean and Bun as pinned build tools. These are upstream projects, not ontofactory's own proof system. See [Attribution](ATTRIBUTION.md#bend) for the exact revision, licenses and adapted proof example.
