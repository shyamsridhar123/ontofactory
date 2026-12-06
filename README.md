<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img src="docs/assets/hero-light.svg" alt="A rubber hose cartoon of a factory floor. A paper note with a GO tag drops onto a conveyor belt and pulls the light chain, and the room goes dark. Through the night the belt carries it past a signpost that points it to the test lane, three tin robots marked plan, build and check, and a stamping press. A lamp comes on over each station as the note arrives, and the press stamps a check mark on it. A STOP switch hangs on the wall." width="100%">
  </picture>
</p>

<h1 align="center">ontofactory</h1>

<h3 align="center">Lights out. Keep the receipts.</h3>

<p align="center">
  A software factory for enterprise apps, built for the night shift. Label a GitHub issue <code>factory:go</code>, and a scheduled shift takes it from intake to a merged pull request, then deploys and smoke-tests it. The router picks a lane from the issue text: tests for an ordinary change, an executable spec for finance and policy logic, or a human decision first. Test-lane work can go the whole way with nobody at the console.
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
</p>

<p align="center">
  <b>New:</b>
  <a href="#lights-out">Scheduled shifts</a> &middot;
  <a href="docs/DESIGN.md#where-agent-written-code-runs">The agent cell</a> &middot;
  <a href="docs/architecture.md#guards-for-runs-with-no-person">Guards for runs with no person</a>
</p>

<p align="center">
  <a href="docs/getting-started.md">Getting started</a> &middot;
  <a href="docs/architecture.md">Architecture</a> &middot;
  <a href="docs/how-it-works.md">How it works</a> &middot;
  <a href="docs/commands.md">Commands</a>
</p>

## Lights out

`ontofactory shift` is one pass of the factory. `tools/shift_task.py` registers it with Task Scheduler to run every 30 minutes, and each pass moves at most one item on. In the test lane, with [`[approval] approver`](docs/configuration.md) set, no stage waits for a person. The larkspur-erp sandbox sets a simulated approver. A proof-lane item still waits for a person at decide, and a failed stage waits for a person.

| Guard | What it does |
| --- | --- |
| Intake filter | Takes an issue only when a login in [`[intake] allow`](docs/configuration.md) opened it and added the `factory:go` label |
| [Agent cell](docs/DESIGN.md#where-agent-written-code-runs) | Runs each agent call in a container with no credential, on a copy of the checkout without `.git` |
| Model gateway | Is the agent cell's one way out. It passes model calls only, meters each reply, and refuses calls at the day cap plus 10 USD |
| Prove cell | Runs `ontofactory prove` with no network and no credential |
| GitHub App | Posts the `factory-ci` check run. larkspur-erp's ruleset requires that check from the App |
| Release guard | Brings back the last good release when smoke fails |
| [STOP](docs/configuration.md#operator-files) and day cap | STOP stops a shift, a stage or an agent call before it starts. The day cap refuses agent calls once the UTC day's calls cost `[engine] day_cap_usd` |

Two gaps are open: the larkspur-erp test and smoke containers can reach services on the host's loopback, and agent code in the prove cell can still change the clause verdicts that the cell reports. [Architecture](docs/architecture.md#guards-for-runs-with-no-person) explains each guard.

## How it works

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/pipeline-dark.svg">
    <img src="docs/assets/pipeline-light.svg" alt="The twelve stages in order: intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy and smoke. The human lane stops after route. The test lane skips decide. Verify sends failures to a fix agent, up to three times by default." width="100%">
  </picture>
</p>

Each issue moves through twelve stages. Route picks the lane, and a human-lane item stops there. In the proof lane, decide waits until a person answers every decision card. Verify runs the tests, the proof and the seven check rules, and sends failures to a fix agent. A stage that waits for a person, or fails, stops the run, and the next run starts again at that stage. [How it works](docs/how-it-works.md) covers each stage, the lanes and what verify checks.

## What makes it different

### Routing reads the issue text

Microsoft Decision-1.1 reads each issue's title, body and labels, and no code. It answers three questions: the work type, the lane, and whether the change touches money or access. A keyword rule sets the floor, so by default the router can raise a lane but not lower it.

### Proof-Driven Development for risky changes

The proof lane follows Proof-Driven Development as GitHub Next and Microsoft Research describe it for PDD Kit. The spec exists before the code, and the pull request carries a receipt that labels each requirement proved, checked, trusted, uncovered or refuted.

### A log you can replay

Each stage attempt, route decision, agent call, human action, push and CI round adds a line to `factory-runs/attempts.jsonl`, and each line holds the sha256 of the line before it. `ontofactory replay` recomputes the decision lines from the log and git objects alone, and prints `match` or `MISMATCH` for each line.

## The ontology

ontofactory builds two maps of an app: an AST code graph, and an ontology of its entities, fields, roles, lifecycle events, requirements and contracts. Every agent gets a brief from the ontology, and the seven check rules read both maps and the diff. Adapters for Frappe, Django and SQL read the app's declarations from files, and never run its code. A term that NVIDIA Auto Ontology proposes goes in only after a person certifies it. `ontology export` writes the ontology as RDF, with an OWL schema and SHACL shapes. [Configuration](docs/configuration.md#adapters) covers the adapters, and [DESIGN.md](docs/DESIGN.md#ontology) the schema.

## Quickstart

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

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
`ontology build` | Builds the ontology; `stats`, `validate`, `migrate`, `export` (RDF) and `shacl` work on the saved file
`catalog dump` | Writes a database's catalog snapshot, which the SQL adapter reads
`infer normalize` | Saves an [Auto Ontology harvest](tools/autoontology/README.md); `infer certify` and `infer reject` record a person's decision on one fact
`brief` | Prints the ontology brief that an agent gets for a text
`route` | Routes an issue text as the factory would
`plan` | Runs intake, route and plan for an item
`run` | Starts or resumes an item, and stops when a stage waits or fails
`shift` | Runs one scheduled pass of the factory
`prove` | Checks an item's spec against the code
`receipt` | Proves an item and writes its receipt
`check` | Runs the seven check rules on the change between two commits
`replay` | Recomputes an item's decision lines from the factory log
`metrics` | Summarizes the run record

## Status

ontofactory is at version 0.2.0, and its test suite passes in CI. Its test bed is [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp), an ERPNext v16.61.0 sandbox for Larkspur Field Supply Co., a fictitious firm, where approvals are simulated. The current build has run no item yet, on a shift or by hand.

## Docs

| Page | Read it to |
| --- | --- |
| [Getting started](docs/getting-started.md) | Install ontofactory, try it with no service, and run it on the Larkspur sandbox |
| [Architecture in plain words](docs/architecture.md) | See the whole system on one page: a sketch, the stages, the parts, the guards for runs with no person, and where each part runs |
| [How it works](docs/how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify, the factory log and the engine |
| [Configuration](docs/configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes, the environment variables and the operator files, such as STOP |
| [Commands](docs/commands.md) | Look up each command's options, with an example, from `index` to `shift` |
| [Auto Ontology harvest](tools/autoontology/README.md) | Run NVIDIA Auto Ontology on a database, then review what it found |
| [Design](docs/DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, agent cell, guards, factory log and replay |

The [docs index](docs/README.md) lists the same pages.

## Notice

`src/ontofactory/ontology/autoontology/` holds `models.py` and `rules.py` from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) at commit d5217e0, under the Apache License 2.0 in that folder's `LICENSE`. They are unchanged except for one import line in `rules.py`.
