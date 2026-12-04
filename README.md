<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img src="docs/assets/hero-light.svg" alt="A small yellow robot carries a GitHub issue along a track toward a check mark." width="100%">
  </picture>
</p>

<h1 align="center">ontofactory</h1>

<p align="center"><b>From GitHub issue to deployed change, with checks sized to the risk.</b></p>

<p align="center">
  <a href="docs/getting-started.md">Getting started</a> &middot;
  <a href="docs/how-it-works.md">How it works</a> &middot;
  <a href="docs/commands.md">Commands</a>
</p>

ontofactory takes a GitHub issue through twelve stages, from intake to a merged, deployed and smoke-tested change. Claude Code agents on Microsoft Foundry write the plan, the code and the fixes. Each issue gets a lane, and the lane sets how much proof its change needs: tests, a formal spec, or a person's decision.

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

### Two maps brief the agents and feed the checks

ontofactory builds an AST code graph of the app with graphify, or with Python's `ast` module. It also builds an ontology of the app: its entities, fields and roles, its lifecycle events, and the requirements and contracts in its specs. The ontology names no framework. An adapter reads one framework's declarations into it. The Frappe adapter reads DocTypes, custom fields and `hooks.py`. The Django adapter reads models, signals, transitions, URL names and role maps with Python's `ast` module, without Django installed. The SQL adapter reads a committed catalog snapshot of a database: its tables, columns, keys, triggers and grants. Each field gets a semantic type, such as money, and personal data gets a category from NVIDIA Auto Ontology's PII rules. Terms, descriptions and joins that Auto Ontology infers from a database reach the ontology only when a person certifies them, or when a measured join passes a value test. `ontology export` writes the ontology as N-Triples, the schema as OWL and the SHACL shapes, with the standard library. The optional `semantica` extra adds Turtle, JSON-LD and `ontology shacl`, which checks the ontology with Semantica and pySHACL. Every agent gets a brief from the ontology. The agents that plan, implement and fix, and the over-promise reviewer, also get an impact list from both maps. The seven `ontofactory check` rules read the maps and the diff at the end of verify. By default they only log what they find.

### Proof-Driven Development for risky changes

The proof lane follows Proof-Driven Development as GitHub Next and Microsoft Research describe it for PDD Kit. Agents write decision cards and an executable spec, `specs/<item-id>/contracts.py`, before any code exists. Verify checks each clause, runs a mutation check on each `ensures` clause, and runs the trusted-boundary tests. The pull request carries a receipt that labels each requirement proved, checked, trusted, uncovered or refuted.

### A log you can replay

The runner appends a line to `factory-runs/attempts.jsonl` for each stage attempt, route decision, agent call, human action, push and CI round. Each line holds the sha256 of the line before it, and the runner posts each line's sha256 to GitHub as a commit status. `ontofactory replay` recomputes the decision lines from the log and git objects, without calling GitHub or Decision-1.1. It prints `match` or `MISMATCH` for each line.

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
`run` | Starts or resumes an item, and stops when a stage waits for a person or fails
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
| [How it works](docs/how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify and the factory log |
| [Configuration](docs/configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes and the environment variables |
| [Commands](docs/commands.md) | Look up each command's options, with an example |
| [Design](docs/DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, factory log and replay |

## Notice

`src/ontofactory/ontology/autoontology/` holds `models.py` and `rules.py` from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) at commit d5217e0, under the Apache License 2.0 in that folder's `LICENSE`. They are unchanged except for one import line in `rules.py`.
