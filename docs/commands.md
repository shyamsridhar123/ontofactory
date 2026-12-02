# Commands

Every command takes `--repo` (default: the current folder). Exit codes: 0 done, 1 a check failed, 2 a usage or configuration error.

## index

`index` builds the code graph of `graph_paths` and saves it to `.ontofactory/cache/code-graph.json`. `--backend` is `auto` (graphify, else pyast), `graphify` or `pyast`.

```bash
ontofactory index --repo ../larkspur-erp
```

## ontology

`ontology build` builds the ontology from DocType metadata, hooks, source, specs, receipts and the code graph, and saves `.ontofactory/ontology.json`. `ontology stats` and `ontology validate` read the saved file.

```bash
ontofactory ontology build --repo ../larkspur-erp
```

## brief

`brief` prints the ontology brief an agent prompt gets for a text, at most `--max-tokens` (default 400, estimated as characters / 4). A link or an image tag in the text names no concept: an http or https URL, the target of a markdown link or image, or a whole HTML `<img>` tag.

```bash
ontofactory brief --repo ../larkspur-erp "Sales orders with big discounts need a manager to approve them"
```

## route

`route` routes an issue text as the factory would, from the text alone. It prints the lane, the part of the lane policy that set it, the work type, each answer's probabilities and the reasons. `--json` prints the full decision. `--backend` overrides `[router] backend`.

```bash
ontofactory route --repo ../larkspur-erp "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

## plan

`plan` runs intake, route and plan for an item, then prints its spec landscape and decision cards. It never runs decide. `--issue` names the GitHub issue the first time. `--replan` runs plan again after cards are answered.

```bash
ontofactory plan LFS-1 --issue 1 --repo ../larkspur-erp
```

## run

`run` starts or resumes an item. It stops when a stage waits for a person or fails, and its `next:` line says why.

- `--restart-from <stage>` runs a stage and every later stage again.
- `--incident TITLE --body TEXT --suspects PR_URL` opens an incident issue and runs it.
- `--lane test` or `--lane proof` sends a human-lane item on; `--by NAME` names who decided (default: `[approval] approver`).
- `--approver-kind person|simulated|agent` and `--active-minutes` record who acted in the run and for how long. Without them, a sandbox with an `[approval] approver` logs simulated and 0 minutes. `plan` takes the same two options.

When the implement or fix agent finds that the contract cannot be met, it appends a decision card, and the run goes back to wait at decide.

```bash
ontofactory run LFS-1 --repo ../larkspur-erp
```

## prove

`prove` checks `specs/<item-id>/contracts.py` against the code: verification, the mutation check and the trusted-boundary tests. It lists every refuted clause, uncovered requirement, vacuous or untested clause, failing test and unreadable requirement line, and exits 1 if there is any.

- `--ci` also fails a spec with an open or unreadable decision card, or one that changed after decide froze it. With no item, it proves every spec under `specs_dir`, and it passes when there is no spec yet.
- `--no-trusted-run` checks that each trusted-boundary test exists and marks it `listed`, without running it. Use it in CI where another job runs the tests on a real site.
- `--method` is `exhaustive`, `property`, `sampled`, `symbolic` (CrossHair) or `verus`. The default, `auto`, is exhaustive up to 2,000,000 inputs.

```bash
ontofactory prove LFS-1 --repo ../larkspur-erp
```

## receipt

`receipt` proves an item, writes `specs/<item-id>/receipt.md` and `receipt.json`, and prints the receipt. `receipt.json` is the evidence that `ontology build` reads.

```bash
ontofactory receipt LFS-1 --repo ../larkspur-erp
```

## metrics

`metrics` summarizes `factory-runs/lifecycle.json`: items by lane, abstentions, agent cost, change failure rate, escaped defects, and per item the stage results, receipt counts and lead time. `--router` adds the local router's scores on the held-out set.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

## replay

`replay` recomputes an item's decision lines in the factory log and prints `<seq> match` or `<seq> MISMATCH <detail>` for each line. It reads only the log, git objects in the repository and the untracked `.ontofactory/upstream/` snapshot. It never calls GitHub or Decision-1.1, and it leaves the working tree as it found it. It answers only the lines that the ontofactory commit given as `--at` wrote, so run it from a checkout of that commit. It exits 0 only when every line matches.

- `--lean` prints the lean factory's verdict for each line instead.
- `--graph FILE` and `--ontology FILE` recompute with a saved code graph or ontology in place of the ones replay builds.

```bash
ontofactory replay --repo ../larkspur-erp --record ../larkspur-erp/factory-runs/attempts.jsonl --item LFS-1 --at "$(git rev-parse HEAD)"
```

## check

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

## Claude Code commands

In Claude Code, `/pdd-plan LFS-1 --issue 1 --repo ../larkspur-erp` and `/pdd-prove LFS-1 --repo ../larkspur-erp` (from `.claude/commands/`) run the same commands. They walk through the output without answering cards or editing `specs/`.
