<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img src="docs/assets/hero-light.svg" alt="A small yellow robot sends a GitHub issue along a rail of twelve stops, over a small ontology graph. Each stop lights up as the issue passes, and the issue lands as a check mark." width="100%">
  </picture>
</p>

<h1 align="center">ontofactory</h1>

<h3 align="center">Ship at agent speed. Keep the receipts.</h3>

<p align="center">
  A software factory for enterprise apps. Hand it a GitHub issue, and it takes the issue from intake to a merged pull request, then deploys and smoke-tests it with your commands. Claude Code agents write the plan, the code and the fixes, with Claude models deployed in Microsoft Foundry. The router picks a lane from the issue text: tests for an ordinary change, an executable spec for finance and policy logic, or a human decision first.
</p>

<p align="center">
  <a href="#one-ontology-for-frappe-django-and-sql"><img src="https://img.shields.io/badge/Django-2E5DAA" alt="Django"></a>
  <a href="#the-ontology"><img src="https://img.shields.io/badge/Ontology-2E5DAA" alt="Ontology"></a>
  <a href="#standard-rdf-out"><img src="https://img.shields.io/badge/RDF-2E5DAA" alt="RDF"></a>
  <a href="#standard-rdf-out"><img src="https://img.shields.io/badge/OWL-2E5DAA" alt="OWL"></a>
  <a href="#standard-rdf-out"><img src="https://img.shields.io/badge/SHACL-2E5DAA" alt="SHACL"></a>
  <a href="#one-ontology-for-frappe-django-and-sql"><img src="https://img.shields.io/badge/SQL-2E5DAA" alt="SQL"></a>
  <a href="#routing-reads-the-issue-text"><img src="https://img.shields.io/badge/Microsoft--Decision--1.1-2E5DAA" alt="Microsoft-Decision-1.1"></a>
  <a href="docs/how-it-works.md#the-engine"><img src="https://img.shields.io/badge/Microsoft_Foundry-2E5DAA" alt="Microsoft Foundry"></a>
</p>

<p align="center">
  <b>New:</b>
  <a href="#one-ontology-for-frappe-django-and-sql">Django and SQL adapters</a> &middot;
  <a href="#auto-ontology-certified-by-a-person">Auto Ontology harvests</a> &middot;
  <a href="#standard-rdf-out">RDF, OWL and SHACL export</a>
</p>

<p align="center">
  <a href="docs/getting-started.md">Getting started</a> &middot;
  <a href="docs/how-it-works.md">How it works</a> &middot;
  <a href="docs/commands.md">Commands</a>
</p>

## How it works

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/pipeline-dark.svg">
    <img src="docs/assets/pipeline-light.svg" alt="The twelve stages in order: intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy and smoke. The human lane stops after route. The test lane skips decide. Verify sends failures to a fix agent, up to three times by default." width="100%">
  </picture>
</p>

Each issue moves through twelve stages. Route, the second stage, picks the lane, and a human-lane item stops there. In the proof lane, decide waits until a person answers every decision card. Verify runs the tests, the proof and the checks, and sends failures to a fix agent, up to `[pdd] max_fix_attempts` times. If the branch weakens the test suite or a frozen check, verify stops for a person. A stage that waits for a person, or fails, stops the run, and the next `ontofactory run` starts again at that stage.

[How it works](docs/how-it-works.md) covers each stage, the lane policy and what verify checks.

## The three lanes

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/lanes-dark.svg">
    <img src="docs/assets/lanes-light.svg" alt="The three lanes. Test: a short plan and tests. Proof: decision cards, a spec and a proof. Human: a person decides first." width="100%">
  </picture>
</p>

| Lane | For | What the factory does |
| --- | --- | --- |
| test | An ordinary change | Plan writes the requirements and a build plan. Verify runs the repository tests, and the receipt says that no proof was attempted. |
| proof | Money, approvals, pricing or permissions logic | Agents write decision cards and an executable spec. A person answers every card before implement starts. Verify proves the spec, runs a mutation check and runs the tests. |
| human | A change that a person must decide first | The factory stops after route. A person sends the item on with `ontofactory run <item-id> --lane test --by <name>`, or `--lane proof`. |

A test-lane item can still move to the proof lane. A test-lane agent can send it there, and so can the R-MONEY and R-ACCESS check rules in block mode.

## What makes it different

### Routing reads the issue text

Microsoft Decision-1.1 answers three questions about each issue: its work type, its lane, and whether it touches money or access. It reads the issue's title, body and labels, and no code. A keyword rule sets the floor, so by default the router can raise a lane but not lower it.

### Proof-Driven Development for risky changes

The proof lane follows Proof-Driven Development as GitHub Next and Microsoft Research describe it for PDD Kit. Agents write decision cards and an executable spec, `specs/<item-id>/contracts.py`, before any code exists. Verify checks each clause, runs a mutation check on each `ensures` clause, and runs the trusted-boundary tests. The pull request carries a receipt that labels each requirement proved, checked, trusted, uncovered or refuted.

### A log you can replay

The runner appends a line to `factory-runs/attempts.jsonl` for each stage attempt, route decision, agent call, human action, push and CI round. Each line holds the sha256 of the line before it, and the runner posts each line's sha256 to GitHub as a commit status. `ontofactory replay` recomputes the decision lines from the log and git objects, without calling GitHub or Decision-1.1. It prints `match` or `MISMATCH` for each line.

## The ontology

ontofactory builds two maps of an app. The first is an AST code graph, from graphify or from Python's `ast` module. The second is an ontology: the app's entities, fields and roles, its lifecycle events, and the requirements and contracts in its specs. Every agent gets a brief from the ontology. The agents that plan, implement and fix, and the over-promise reviewer, also get an impact list from both maps. The seven `ontofactory check` rules read the maps and the diff at the end of verify. By default they only log what they find.

### One ontology for Frappe, Django and SQL

The ontology names no framework. An adapter reads one framework's declarations into it.

| Adapter | What it reads |
| --- | --- |
| Frappe | DocTypes, custom fields, controllers and `hooks.py` |
| Django | Models, signals, `save`, `delete` and `clean` overrides, `django_fsm` transitions, URL names and role maps |
| SQL | A catalog snapshot from `catalog dump`: tables, views, columns, keys, triggers and grants |

An adapter reads files only. It never imports or runs the app's code, and it opens no database connection. The Django adapter reads Python with the `ast` module, so you do not install Django. Each field gets one of 13 semantic types, such as money, status or reference. NVIDIA Auto Ontology's PII rules give personal data one of 14 categories. These rules run in every build, and they read names only, never values.

### Auto Ontology, certified by a person

NVIDIA Auto Ontology proposes business terms, descriptions and joins for a database. [tools/autoontology](tools/autoontology/README.md) runs it in Docker, on a network with no route out. The one way out is a gateway that forwards only to two model deployments on one Azure resource. The gateway logs token counts and the sha256 of each body, never the body.

A term or a description goes into the ontology only after a person certifies it with `infer certify`. A join also goes in when a measured value test passes. A person's decision lapses when a later harvest changes the fact. The ontology build itself never calls a model. The harvest reads SQLite databases only. Auto Ontology sends up to 5 sample values per column to the model, so run a harvest only on fictitious or masked data.

### Standard RDF out

`ontology export` writes the ontology graph as N-Triples, and its OWL schema and SHACL shapes as Turtle, with the standard library. The optional `semantica` extra adds the graph as Turtle and JSON-LD. It also adds `ontology shacl`, which checks the ontology against the shapes with Semantica and pySHACL. To install the extra, run `uv sync --extra semantica`.

## Quickstart

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/shyamsridhar123/ontofactory.git
cd ontofactory
uv sync
uv run ontofactory route --backend local \
  "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

The local model needs no service. It sends this text to the proof lane:

```text
CLI-1: lane proof (set by keyword), work type feature, abstained False, backend local
  work_type: feature (feature 0.70, bug 0.24, chore 0.06, incident 0.00, question 0.00)
  lane: proof (proof 0.77, human 0.20, test 0.03)
  touches_money_or_access: yes (yes 0.96, no 0.04)
reasons:
  - work_type: feature (top feature p=0.70, local)
  - lane: proof (top proof p=0.77, local)
  - touches_money_or_access: yes (p_yes=0.96, local)
```

[Getting started](docs/getting-started.md) goes on to the code graph, the ontology and a full run on the Larkspur sandbox.

## Commands

Every command takes `--repo`, the target repository (default: the current folder). [Commands](docs/commands.md) gives each command's options with an example.

Command | What it does
--- | ---
`index` | Builds the code graph of `[ontology] graph_paths`
`ontology build` | Builds the ontology; `ontology stats` and `ontology validate` read the saved file; `ontology migrate` writes a saved version 1 ontology as version 2; `ontology export` writes it as RDF; `ontology shacl` checks it with SHACL
`catalog dump` | Writes a database's tables, columns, keys, triggers and grants to a catalog snapshot, which the SQL adapter reads
`infer normalize` | Writes the snapshot of an Auto Ontology harvest, which [tools/autoontology](tools/autoontology/README.md) runs; `infer certify` and `infer reject` record a person's decision on one fact
`brief` | Prints the ontology brief that an agent prompt gets for a text
`route` | Routes an issue text as the factory would, from the text alone
`plan` | Runs intake, route and plan for an item, then prints its spec landscape and decision cards
`run` | Starts or resumes an item, and stops when a stage waits or fails
`shift` | Runs one scheduled pass, which moves at most one ready item on: a merged item first, then the oldest ready `factory:go` issue. It starts nothing while STOP is set, the day cap is reached or another shift holds the lease
`prove` | Checks an item's spec against the code
`receipt` | Proves an item and writes its receipt
`check` | Runs the seven check rules on the change between two commits
`replay` | Recomputes an item's decision lines from the factory log
`metrics` | Summarizes the run record, and with `--router` scores the local router

## Status

ontofactory is at version 0.2.0. Its test bed is [larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp), an ERPNext v16.61.0 sandbox for Larkspur Field Supply Co., a fictitious firm. Approvals there are simulated. The current build has run no item yet, and its test suite passes in CI.

## Docs

| Page | Read it to |
| --- | --- |
| [Getting started](docs/getting-started.md) | Install ontofactory, try it with no service, and run it on the Larkspur sandbox |
| [Architecture in plain words](docs/architecture.md) | See the whole system on one page: a sketch, the stages, the parts, the guards and where each part runs |
| [How it works](docs/how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify and the factory log |
| [Configuration](docs/configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes and the environment variables |
| [Commands](docs/commands.md) | Look up each command's options, with an example |
| [Auto Ontology harvest](tools/autoontology/README.md) | Run NVIDIA Auto Ontology on a database, then review what it found |
| [Design](docs/DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, factory log and replay |

## Notice

`src/ontofactory/ontology/autoontology/` holds `models.py` and `rules.py` from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) at commit d5217e0, under the Apache License 2.0 in that folder's `LICENSE`. They are unchanged except for one import line in `rules.py`.
