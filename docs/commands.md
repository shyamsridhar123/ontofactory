# Commands

Run the installed `ontofactory` command from the trusted factory environment. Every command takes `--repo` (default: the current folder). Exit code 1 means a check or stage failed; 2 usually indicates a usage or configuration error. A waiting `run` can exit 0: read its stage status and `next:` line before treating it as complete.

## index

`index` builds the code graph of `graph_paths` and saves it to `.ontofactory/cache/code-graph.json`. `--backend` is `auto` (graphify, else pyast), `graphify` or `pyast`.

```bash
ontofactory index --repo ../larkspur-erp
```

## ontology

`ontology build` builds the ontology from what the enabled [adapters](configuration.md#adapters) read, source, specs, receipts and the code graph, and saves `.ontofactory/ontology.json`. For the Larkspur sandbox the Frappe adapter reads DocType metadata and hooks. For a Django app, the Django adapter reads the models, signals, transitions, URL names and role maps under `code_paths`. This config turns it on for InvenTree, whose apps are in `src/backend/InvenTree`:

```toml
[ontology]
adapters = ["django"]
code_paths = ["src/backend/InvenTree"]
graph_paths = ["src/backend/InvenTree"]
role_maps = ["users.ruleset:get_ruleset_models"]
```

`ontology stats` and `ontology validate` read the saved file, or the file `--in` names. `stats` counts the fields with personal data by category.

`ontology migrate --in FILE --out FILE` writes a saved ontology of an older version as the current version 2. `Ontology.load` runs the same migration on each file it reads.

`ontology export` writes the saved ontology, or the file `--in` names, as [RDF](DESIGN.md#rdf-export). It writes to `--out`, or to standard output. Both get the same bytes: UTF-8 with LF line ends, whatever the console's code page. `--format` chooses the output:

- `nt`, the default: the graph as N-Triples. The lines are sorted and there are no blank nodes, so one graph always gives the same bytes. `--check` reads the N-Triples back and compares the nodes and edges with the source. It exits 1 when a record differs.
- `owl`: the schema as OWL, in Turtle. This format reads no ontology.
- `shacl`: the SHACL shapes for the ontology, in Turtle.
- `ttl` and `jsonld`: the graph as Turtle or JSON-LD. These formats need the `semantica` extra.

`ontology shacl` checks the ontology against its SHACL shapes with Semantica and pySHACL. It prints each violation and exits 1 when there is one. It needs the `semantica` extra. To install the extra, run `uv sync --extra semantica`. Without the extra, `ontology shacl` and the `ttl` and `jsonld` formats exit 2 and give the install command.

```bash
ontofactory ontology build --repo ../larkspur-erp
ontofactory ontology build --repo ../inventree
ontofactory ontology migrate --in old/ontology.json --out ontology.v2.json
ontofactory ontology export --repo ../larkspur-erp --out larkspur.nt --check
ontofactory ontology export --format owl --out ontofactory.owl.ttl
ontofactory ontology shacl --repo ../larkspur-erp
```

## catalog

`catalog dump --name N --dsn D` writes `.ontofactory/catalog/N.json`: the tables, views, columns, keys, triggers and grants of a database. The SQL adapter builds from this file. The dump runs SELECTs only, and the file holds no row, sample value or row count. It records the server version. `--tables` takes comma-separated globs over `<table>` or `<schema>.<table>`. The DSN has one of three forms:

- `sqlite:<path>` reads the file through Python's `sqlite3`, opened read-only.
- `docker-postgres:<container>/<db>?user=<role>` runs `psql` in the container through `docker exec`, in a read-only session.
- `docker-mysql:<container>/<db>?user=<role>` runs `mariadb`, or else `mysql`, in the container the same way.

A password comes from [`ONTOFACTORY_DB_PASSWORD`](configuration.md#environment-variables). It reaches the container through docker's environment, never on a command line.

```bash
ontofactory catalog dump --repo ../shop --name shop --dsn sqlite:../shop/data/shop.sqlite
ontofactory catalog dump --repo ../shop --name sales --dsn "docker-postgres:shop-db-1/shop?user=reader" --tables "sales.*"
```

## infer

`infer` works on the facts that NVIDIA Auto Ontology inferred from a database ([docs/DESIGN.md, "Auto Ontology's inferred facts"](DESIGN.md#auto-ontologys-inferred-facts)).

- `infer normalize --name N` reads [the files a harvest wrote](../tools/autoontology/README.md#what-a-harvest-writes) under `.ontofactory/inferred/` with the catalog `N.json`. It writes `.ontofactory/inferred/autoontology.json`, one fact per line. The same files always give the same bytes.
- `infer certify KEY --by NAME [--note TEXT]` records that a person certified the fact KEY. A certified term, description, join or pii fact reaches the ontology.
- `infer reject KEY --by NAME --reason TEXT` records that a person rejected it. The build lists a rejected fact in its drop report.

Both decisions go to `.ontofactory/inferred/decisions.jsonl` with the sha256 of the fact's record. When `[approval] card_approvers` is set, NAME must be one of the names. A decision lapses when a new harvest changes its fact: the build warns `certification lapsed: KEY`, and the fact needs a new decision.

```bash
ontofactory infer normalize --repo ../shop --name shop
ontofactory infer certify "term|Entity:ORD_HDR|Sales Order" --repo ../shop --by "Pat Lee"
ontofactory infer reject "join|Field:ORD_HDR.APPR_BY|Field:EMP.EMP_ID" --repo ../shop --by "Pat Lee" --reason "too few approvers to tell"
```

## brief

`brief` prints the ontology brief an agent prompt gets for a text, at most `--max-tokens` (default 400, estimated as characters / 4). A link or an image tag in the text names no concept: an http or https URL, the target of a markdown link or image, or a whole HTML `<img>` tag.

```bash
ontofactory brief --repo ../larkspur-erp "Sales orders with big discounts need a manager to approve them"
```

## route

`route` routes an issue text as the factory would, from the text alone. It prints the lane, the part of the [lane policy](how-it-works.md#routing) that set it, the work type, each answer's probabilities and the reasons. `--json` prints the full decision. `--backend` overrides `[router] backend`.

```bash
ontofactory route --repo ../larkspur-erp "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
```

## plan

`plan` runs up to and including plan. It shows the decision cards and, for Python specs, the spec landscape. It never runs decide. `--issue` names the GitHub issue the first time. `--replan` requests a new plan. For an enrolled Bend item, planning and its independent reviews require the isolated agent cell; none of them grants law approval.

```bash
ontofactory plan LFS-1 --issue 1 --repo ../larkspur-erp
```

## run

`run` starts or resumes an item. It stops when a [stage](how-it-works.md#stages) waits or fails. Inspect the stage evidence for the reason; `next:` names the pending stage.

- `--restart-from <stage>` requests a rerun starting there. It cannot waive Bend approval, reset the repair allowance, or rewind an unresolved or completed merge.
- `--incident TITLE --body TEXT --suspects PR_URL` opens an incident issue and runs it.
- `--lane test` or `--lane proof` sends a human-lane item on; `--by NAME` names who decided (default: `[approval] approver`). `--lane test` cannot bypass Bend enrollment.
- `--approver-kind person|simulated|agent` and `--active-minutes` record who acted in the run and for how long. Without them, a Python sandbox with an `[approval] approver` logs simulated and 0 minutes. `plan` takes the same two options. These reporting flags cannot grant Bend law or release approval.

When the implement or fix agent finds that the contract cannot be met, it appends a decision card, and the run goes back to wait at decide.

```bash
ontofactory run LFS-1 --repo ../larkspur-erp
```

### Recover a Bend item

| What happened | What to do |
| --- | --- |
| `invalid-or-incomplete` proof | Inspect the checker diagnostic. In `run`, only this outcome can trigger a bounded repair of code or proof under the same approved laws. Exhausting the allowance stops the item; restarting is not a new allowance. A rejected proof does not establish that the law is false. |
| `unavailable`, `timeout`, `protocol-error` or `cancelled` | Check the pinned local image, Docker and the checker output; correct the operational cause before retrying. These outcomes do not spend a proof-repair attempt or prove anything. |
| Stale approval or evidence | If the issue changed, restart from intake. If the laws, cards or frozen checks changed, have the revised plan reviewed and its current digests approved before decide. If the candidate, base or toolchain changed, verify again on clean committed inputs. A receipt or historical replay cannot refresh them. |
| Kernel accepted, but build or application tests failed | Fix the product or its integration, then rerun the gates. The Python bridge, repository suite and a test that failed on the base must all meet the application gate; a kernel pass alone cannot publish a receipt. |
| PR, review, merge or smoke stopped | For a missing review, obtain an eligible review of the current head and resume. Reconcile an unknown merge response before restarting. A failed smoke stays failed even if the last good bundle is restored. Follow [release recovery](bend-release.md), not a manual edit to the ledger. |

## shift

`shift` is one scheduled pass of the factory. It moves one item on at most and writes one line to `~/.ontofactory/shift.log`. It starts nothing when one of these is true:

- The [kill switch](configuration.md#operator-files), `~/.ontofactory/STOP`, exists. While it exists, `run` also starts no stage and no agent call.
- [`[intake] allow`](configuration.md) or `[engine] day_cap_usd` is not set, or in the [agent cell](architecture.md#guards-for-runs-with-no-person) `[engine] usd_per_mtok` is not set.
- Another shift or a turn of the drill runner, `tools/drill_runner.py`, holds the lease, `~/.ontofactory/shift.lease`. In both cases, the shift log says that another shift holds the lease.
- The agent calls of the UTC day cost `[engine] day_cap_usd` or more. In the agent cell, the cost is the model gateway's meter when that is more than Claude Code's estimates.

Otherwise it first takes a merged item from the run record whose next stage did not start or waits. The merge closed the issue of that item, so the issue list does not show it. Then it takes the oldest open `factory:go` issue that an allowed login opened, if the item of that issue is new, waits at a stage, or did not start its next stage. A new item gets the id `GH-<issue number>`. An item that waits for a person at decide or approve is checked again. If that run runs no other stage and the item still waits, the shift takes the next ready item in the same pass. While the clone has uncommitted changes to tracked files, the shift runs only the item of the branch that is checked out. A person answers decision cards on that branch, and decide commits the answers. An agent can also leave changes when its stage fails. Then the shift runs nothing until a person commits or undoes them. A failed stage waits for a person, so the shift does not take that item. `tools/shift_task.py` registers the shift with Task Scheduler, to run every 30 minutes. With `--probe-issue N`, it also registers the drill runner as a second task. That task runs every 30 minutes, 15 minutes after the shift. Each turn runs the [live drills](DESIGN.md#guards-for-runs-with-no-person) that are due.

```bash
ontofactory shift --repo ../larkspur-erp
```

## prove

In a Python-only checkout, `prove` checks `specs/<item-id>/contracts.py` against the code: verification, the mutation check and the trusted-boundary tests. It lists every refuted clause, uncovered requirement, vacuous or untested clause, failing test and unreadable requirement line, and exits 1 if there is any.

- `--ci` also fails a Python spec with an open or unreadable decision card, or one that changed after decide froze it. With no item, it discovers specs under `specs_dir`; an empty Python-only checkout has nothing to prove.
- `--no-trusted-run` is Python-only: it checks that each trusted-boundary test exists and marks it `listed`, without running it. Use it in Python CI where another job runs the tests on a real site.
- `--method` is `exhaustive`, `property`, `sampled`, `symbolic` (CrossHair) or `verus`. The default, `auto`, is exhaustive up to 2,000,000 inputs.

```bash
ontofactory prove LFS-1 --repo ../larkspur-erp
```

For an enrolled Bend item, `prove` reruns the independent kernel, CPU build and application tests on the committed candidate under the approved laws. It records the result but does not call a repair agent or write the receipt files. `prove --ci` includes every enrolled item even when an item is named. Leave `--method` at its default (`auto`); non-default methods and `--no-trusted-run` are rejected, including with `--ci`. There is no Python fallback. See [gate prerequisites](bend-manifest.md#run-the-application-gate).

```sh
ontofactory prove SALE --repo TARGET
ontofactory prove --ci --repo TARGET
```

## qualify-frappe and restore-frappe

`qualify-frappe` checks the candidate, compiles the native policy and tests the application on isolated Bench sites. Add `--rehearse-python-upgrade` for a Python-only baseline, or `--rehearse-recovery` to stay on the candidate package. With either drill, `--checkpoint-dir` retains the last good synthetic site for a later process.

```sh
ontofactory qualify-frappe ITEM --repo TARGET --profile PROFILE --native-sha256 NATIVE --spec-sha256 FROZEN --rehearse-python-upgrade --checkpoint-dir PRIVATE_DIR
ontofactory restore-frappe ITEM --repo TARGET --profile PROFILE --native-sha256 NATIVE --spec-sha256 FROZEN --checkpoint-dir PRIVATE_DIR --binary-sha256 EXPECTED_ELF
```

`restore-frappe` checks the same contract and candidate, then tests the retained package and site without rebuilding. Its output is recovery evidence only, not fresh qualification, human approval or permission to deploy. See [private checkpoint requirements](bend-frappe.md#recover-after-a-runner-restart).

For a [private cold-site upgrade](bend-frappe.md#first-upgrade-of-a-private-cold-site), use `--prepare-python-baseline --checkpoint-dir PRIVATE_DIR` **instead of** either drill on the factory-issued receipt commit. The returned `recovery.site_baseline_sha256` identifies a verified synthetic baseline for operator review. It does not enable delivery.

## bend-approval

On the item branch after `plan`, a person answers each decision card and inspects the proposed laws, assumptions, subject and frozen tests. The first command only displays the digests. Run the second as the local operator **only after review**, substituting the exact displayed values:

```sh
ontofactory bend-approval SALE --repo TARGET
ontofactory bend-approval SALE --repo TARGET --native-sha256 NATIVE_DIGEST --spec-sha256 SPEC_DIGEST
```

Both must match the current spec and the recorded plan review. This grants an approval epoch in the protected ledger; it neither runs the checker nor approves a PR. Do not give the writer access to this command.

## receipt

For a Python item, `receipt` proves the item, writes `specs/<item-id>/receipt.md` and `receipt.json`, and prints the receipt. For Bend, first run `prove`. `receipt` renders a current accepted result from the operator ledger without rerunning the checker. To read the protected checker log by digest instead, use `--diagnostics DIGEST`. `ontology build` checks native receipts against the ledger and the current candidate before reporting a proved law. See [Bend receipts and historical replay](bend-manifest.md#read-a-receipt-or-replay-a-decision).

```bash
ontofactory receipt LFS-1 --repo ../larkspur-erp
ontofactory receipt SALE --repo TARGET
```

## metrics

`metrics` summarizes [`factory-runs/lifecycle.json`](DESIGN.md#lifecyclejson) and the approval lines in the [factory log](how-it-works.md#the-factory-log). It reports items by lane, abstentions, agent cost, change failure rate, escaped defects and merged items by approver. Per item, it reports the stage results, receipt counts and lead time. `--router` adds the local router's scores on the held-out set.

`merged_by_approver` counts each merged item once, by the `approver_kind` of its last approval line in the factory log: `person`, `simulated` or `agent`. A merged item with no approval line counts as `unknown`. A merged item whose last approval line names another kind, or no kind, counts as `unknown` too. The four counts add up to `merged`.

`metrics` cannot read a factory log with a broken hash chain or a cut-off last line. It also cannot read a log that the system does not let it open or read, such as a log without read permission. On Windows, another process can also stop the read, for example when it holds the log open without read sharing or holds an exclusive lock on it. In each case, `metrics` counts every merged item as `unknown`, and `factory_log_error` gives the reason. The other figures in `summary` do not use the factory log, so they do not change. For a readable or missing log, `factory_log_error` is `null`.

Under `fingerprints`, `metrics` counts the [fingerprints](DESIGN.md#verification) on the fix lines of the factory log, one for each failed verify attempt that the fix agent got. Each fingerprint gets `attempts`, the number of fix lines that name it, and `items`, the number of items with those lines. The last failed attempt of a verify that gave up got no fix call, so `attempts` leaves it out. A fix line without an item counts under no fingerprint. A log that cannot be read, such as one with a broken hash chain, leaves only an `error` under `fingerprints`.

Each item's metrics include `fix_attempts` and `fixed_then_failed`. `fixed_then_failed` counts the fix attempts that ended `RESULT: fixed` when the next verify run failed for one of these reasons:

- The repository tests failed.
- In the proof lane, the proof found a problem, such as a refuted clause.
- No test failed on the base and passed on the branch.
- A block-mode check rule fired.

A refusal that stops verify, such as a test-integrity refusal, adds nothing to the count. A move to the proof lane adds nothing either. The count shows how often the fix agent's report and verify disagree. Both counts cover the last verify loop only.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

For the local Python/Bend comparison, use the [campaign driver](getting-started.md#try-bend-in-a-dedicated-sandbox) from the trusted factory checkout, not `metrics`. The guide explains the output directory and optional RDF interpreter.

### Limit one Opus evaluation

The daily limit resets at midnight UTC and normally allows a call already in progress to finish. For one **dedicated checkout** you can also set a persistent evaluation budget. It covers every agent request through this factory's cell for that checkout, including retries, repairs and later runs. This is a model-usage limit at the configured rates, not an Azure invoice cap.

Before any paid call, verify the approved resource and tenant, the actual global standard `claude-opus-5` deployment, its 1M context and its prices. Use `cell = true` and `usd_per_mtok = [5, 6.25, 0.5, 25]`. Keep the same operator, factory version, checkout path and private local storage. Do not share the gateway with another runner. With the reviewed wheel installed, run this once as the operator, replacing `TARGET` with the checkout root and `20` with the approved whole-dollar limit (at most 20):

```sh
python -I -c "from ontofactory.engine.claude import provision_opus_budget; provision_opus_budget(r'TARGET', 20)"
```

This creates a checkout binding under `~/.ontofactory/cell/` and a matching SQLite ledger under `cell/log/`. It does not call a model, start a job, approve laws or grant deployment. A repeat cannot replenish the budget. Keep **both** files, including when rotating logs. Do not move the checkout, change hosts, run an older wheel or use another client: those calls are outside this control.

The gateway serializes requests. Before forwarding each, it reserves 1,048,576 input tokens at the five-minute cache-write price plus all requested output tokens at the standard output price. Only standard Messages calls with client-side tools are eligible. The gateway rejects unsupported settings such as fast mode, server tools and one-hour caching. It releases unused funds only after a complete, attributable response. It can stop well before the nominal limit. A network interruption or missing usage leaves the reservation in place, even after restart. Stop and reconcile with the provider; do not delete or reset the ledger. If prices or provider limits change, do not use this policy until reviewed again.

### Reconcile Bend authoring time and usage

The campaign driver uses a scripted writer. To measure a separate run, keep the item's complete attempt log, the raw event files and a private, isolated export of the gateway log for that item. Run this **read-only** tool from the trusted factory checkout after the run has stopped:

```sh
python -I -B tools/bend_authoring.py --repo TARGET --item ITEM --source operator-run --gateway-log PRIVATE_EXPORT
```

Use `--source scripted` for fixtures, including a scripted upstream behind a real gateway. `--source` is a declaration, not verification. Omit `--gateway-log` to inspect attempts without a meter. Keep the export outside Git. Do not trim out unmatched requests, edit a shared meter or use a time window to guess which calls belonged to a role.

The tool checks the attempt chain and the selected item's event digests, then recounts the CLI's token totals. The gateway logs the SHA256 of a single upstream message ID, never its raw value or the message body. If a JSON object in a reply repeats a field, the gateway still meters usage but omits the message digest. Each reply must match exactly one call across all items, and the four token counts must reconcile. Repeated content blocks in one call count once. A shared ID remains ambiguous even if the event files differ. Missing or unreadable event files for other items, older gateway logs without these digests, missing prices, duplicate replies, uncounted calls and unrelated requests leave the item meter total `null`. A changed event file for the selected item or a broken log fails the report.

- `engine_elapsed_s` and `repair_elapsed_s` sum recorded engine calls, not human work or time waiting for approval. Missing or zero durations are unknown.
- `cli_estimate_usd` is the engine's estimate. `matched_meter_usd` and `repair_meter_usd` use the gateway's configured rates. **Neither is an invoice.** `billed_usd` remains `null`; reconcile actual cost independently with the authorized provider record.
- `approval_events` describes what the log says, including simulated and agent approvals. Even a `person` entry with a review reference can come from a fixture. Verify the exact PR head, App check and human review on GitHub separately.

This report never starts an agent, grants approval or sets `live_acceptance` to true. Before any paid campaign, obtain authorization for the model, budget and destination. Retain the provider record, operator cost decision and [delivery evidence](bend-release.md) separately.

## replay

`replay` recomputes an item's decision lines in the [factory log](how-it-works.md#the-factory-log) and prints `<seq> match` or `<seq> MISMATCH <detail>` for each line. It reads the log, repository Git objects and the untracked `.ontofactory/upstream/` snapshot. A Bend verification decision also needs the archived operator evidence and receipt commit. Replay never calls GitHub, Decision-1.1 or the kernel, and leaves the working tree as it found it. Run it from the factory commit given as `--at`. In normal replay mode it exits 0 only when every line matches. A match verifies that historical decision, not the current candidate.

- `--lean` prints the lean factory's verdict for each line instead.
- `--graph FILE` and `--ontology FILE` recompute with a saved code graph or ontology in place of the ones replay builds.

```bash
ontofactory replay --repo ../larkspur-erp --record ../larkspur-erp/factory-runs/attempts.jsonl --item LFS-1 --at "$(git rev-parse HEAD)"
```

## check

`check` runs the seven rules that end verify on the change between two commits (full SHAs), for an item in a lane, and prints each rule's verdict and findings. It exits 1 when a rule fired and never calls GitHub. `--graph` and `--ontology` work as they do for `replay`. A rule that does not apply to the lane passes.

The rules name no framework. The adapters that the head's config enables say what a framework call is, which modules are tests, what the test environment runs by itself, which fields a change adds, and which declarations and hooks control access. The findings use the first enabled adapter's words. The table gives each rule, and what the Frappe and Django adapters add to it.

| Rule | Lane | Fires on | With the Frappe adapter | With the Django adapter |
| --- | --- | --- | --- | --- |
| B1 | proof | A framework call in a changed function that no trusted entry in the item's `contracts.py` names in its `guards`. `[ontology] framework_packages` adds packages. | Calls to `frappe.*` and `erpnext.*`; `frappe._`, `frappe.throw` and `frappe._dict` are left out. | Calls to `django.*` and `rest_framework.*`; `gettext` and `gettext_lazy` are left out. |
| B2 | both | A changed Python module that the item's `build-plan.md` names by neither path nor dotted module. Test files are left out: the files verify runs as tests, and the adapter's test modules. | | Test modules are `test*.py`, so a change to `tests.py` is left out. |
| B3 | both | A changed function that no test reaches. Reach starts at the functions of test modules, the handlers of events on entities that a test module mentions, the classes that serve an entry point it mentions, and what the framework runs by itself. It then follows calls. | Test modules are `test_*.py`. A test module mentions a DocType by its name as a string. The test site runs `after_install` hooks and `patches.txt` modules. | Test modules are `test*.py`. A test module mentions a model it imports, an `"app.Model"` string and a URL name as a string. The handlers of a model's signals, overrides and transitions are reached with it, and so are the methods of a view that serves a mentioned URL name. Django runs each `AppConfig.ready` and the functions a migration passes to `RunPython`. |
| R-COPY | both | A new or changed field on a lockable entity that does not set `copy_off` and `edit_after_lock` explicitly, or an `intent.md` that does not state the copy behaviour for it. | A submittable DocType, `no_copy` and `allow_on_submit`, and Duplicate and Amend behaviour. | Never fires: Django states no copy rules. |
| R-MONEY | test | A changed function that reads or writes a field of semtype money or percent, or a field `money_fields` lists. The finding names the field's native type. | Currency and Percent fields. | `MoneyField` and its project subclasses. A model's methods read and write the fields of each concrete model they belong to. |
| R-ACCESS | test | A changed access declaration, a new or changed field with an access level above 0, a changed permission hook and the functions it names, or a changed function that calls an access check: a framework function the adapter names, or a function `[ontology] access_calls` lists. | DocPerm rows, `permlevel`, the `has_permission` and `permission_query_conditions` hooks, and calls to `get_roles`, `has_role` or `only_for`. | A changed role map value, `Meta.permissions`, `permission_classes` or `role_required`; the `has_permission` and `has_object_permission` methods of each subclass of a DRF permission class, such as `BasePermission` or `IsAdminUser`, and of the project classes it inherits from; and calls to `user_passes_test`, `permission_required`, `has_perm` or `has_perms`. |
| R-GUARD | proof | A trusted entry whose `guards` is no Symbol, Event, Entity or Field id of the ontology. | The finding says DocEvent and DocType. | The finding says Event and Model. |

```bash
ontofactory check --repo ../larkspur-erp --base "$(git -C ../larkspur-erp merge-base main factory/LFS-1)" --head "$(git -C ../larkspur-erp rev-parse factory/LFS-1)" --item LFS-1 --lane proof
```

## Claude Code commands

In Claude Code, `/pdd-plan LFS-1 --issue 1 --repo ../larkspur-erp` and `/pdd-prove LFS-1 --repo ../larkspur-erp` (from `.claude/commands/`) walk through the Python CLI output without answering cards. For enrolled work use the installed CLI and the [Bend receipt instructions](bend-manifest.md#read-a-receipt-or-replay-a-decision), not the Python walkthrough's labels or options.
