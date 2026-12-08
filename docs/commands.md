# Commands

Every command takes `--repo` (default: the current folder). Exit codes: 0 done, 1 a check failed, 2 a usage or configuration error.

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

`plan` runs intake, route and plan for an item, then prints its spec landscape and decision cards. It never runs decide. `--issue` names the GitHub issue the first time. `--replan` runs plan again after cards are answered.

```bash
ontofactory plan LFS-1 --issue 1 --repo ../larkspur-erp
```

## run

`run` starts or resumes an item. It stops when a [stage](how-it-works.md#stages) waits for a person or fails, and its `next:` line says why.

- `--restart-from <stage>` runs a stage and every later stage again.
- `--incident TITLE --body TEXT --suspects PR_URL` opens an incident issue and runs it.
- `--lane test` or `--lane proof` sends a human-lane item on; `--by NAME` names who decided (default: `[approval] approver`).
- `--approver-kind person|simulated|agent` and `--active-minutes` record who acted in the run and for how long. Without them, a sandbox with an `[approval] approver` logs simulated and 0 minutes. `plan` takes the same two options.

When the implement or fix agent finds that the contract cannot be met, it appends a decision card, and the run goes back to wait at decide.

```bash
ontofactory run LFS-1 --repo ../larkspur-erp
```

## shift

`shift` is one scheduled pass of the factory. It moves one item on at most and writes one line to `~/.ontofactory/shift.log`. It starts nothing when one of these is true:

- The [kill switch](configuration.md#operator-files), `~/.ontofactory/STOP`, exists. While it exists, `run` also starts no stage and no agent call.
- [`[intake] allow`](configuration.md) or `[engine] day_cap_usd` is not set, or in the [agent cell](architecture.md#guards-for-runs-with-no-person) `[engine] usd_per_mtok` is not set.
- Another shift holds the lease, `~/.ontofactory/shift.lease`.
- The agent calls of the UTC day cost `[engine] day_cap_usd` or more. In the agent cell, the cost is the model gateway's meter when that is more than Claude Code's estimates.

Otherwise it first takes a merged item from the run record whose next stage did not start or waits. The merge closed the issue of that item, so the issue list does not show it. Then it takes the oldest open `factory:go` issue that an allowed login opened, if the item of that issue is new, waits at a stage, or did not start its next stage. A new item gets the id `GH-<issue number>`. An item that waits for a person at decide or approve is checked again. If that run runs no other stage and the item still waits, the shift takes the next ready item in the same pass. While the clone has uncommitted changes to tracked files, the shift runs only the item of the branch that is checked out. A person answers decision cards on that branch, and decide commits the answers. An agent can also leave changes when its stage fails. Then the shift runs nothing until a person commits or undoes them. A failed stage waits for a person, so the shift does not take that item. `tools/shift_task.py` registers the shift with Task Scheduler, to run every 30 minutes.

```bash
ontofactory shift --repo ../larkspur-erp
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

For a Python item, `receipt` proves the item, writes `specs/<item-id>/receipt.md` and `receipt.json`, and prints the receipt. For an enrolled Bend item, first run `prove`. `receipt` then renders the accepted result from the operator ledger without running the checker again. `ontology build` checks native receipts against that ledger and the current candidate before reporting a proved law. See [Bend receipts and historical replay](bend-manifest.md#read-a-receipt-or-replay-a-decision).

```bash
ontofactory receipt LFS-1 --repo ../larkspur-erp
```

## metrics

`metrics` summarizes [`factory-runs/lifecycle.json`](DESIGN.md#lifecyclejson): items by lane, abstentions, agent cost, change failure rate, escaped defects, and per item the stage results, receipt counts and lead time. `--router` adds the local router's scores on the held-out set.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

## replay

`replay` recomputes an item's decision lines in the [factory log](how-it-works.md#the-factory-log) and prints `<seq> match` or `<seq> MISMATCH <detail>` for each line. It reads only the log, git objects in the repository and the untracked `.ontofactory/upstream/` snapshot. It never calls GitHub or Decision-1.1, and it leaves the working tree as it found it. It answers only the lines that the ontofactory commit given as `--at` wrote, so run it from a checkout of that commit. It exits 0 only when every line matches.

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

In Claude Code, `/pdd-plan LFS-1 --issue 1 --repo ../larkspur-erp` and `/pdd-prove LFS-1 --repo ../larkspur-erp` (from `.claude/commands/`) run the same commands. They walk through the output without answering cards or editing `specs/`.
