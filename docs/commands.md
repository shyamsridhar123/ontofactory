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

`shift` is one scheduled pass of the factory. It moves one item on at most and writes one line for the pass to `~/.ontofactory/shift.log`. With [`[crew] repository`](configuration.md) set, and not while `STOP` exists, it then tries to start the card program, [`crew`](#crew), and writes a second line for it, unless the shift is interrupted or ends with an error before that, or cannot write that line. It starts no item when one of these is true:

- The [kill switch](configuration.md#operator-files), `~/.ontofactory/STOP`, exists. While it exists, `run` also starts no stage and no agent call. The shift then does not start the card program, and the shift log gets no second line.
- [`[intake] allow`](configuration.md) or `[engine] day_cap_usd` is not set, or in the [agent cell](architecture.md#guards-for-runs-with-no-person) `[engine] usd_per_mtok` is not set.
- Another shift, a turn of the drill runner, `tools/drill_runner.py`, or a run of the card program holds the lease, `~/.ontofactory/shift.lease`. In each of these cases, the shift log says that another shift holds the lease.
- The agent calls of the UTC day cost `[engine] day_cap_usd` or more. In the agent cell, the cost is the model gateway's meter when that is more than Claude Code's estimates.

Otherwise it first takes a merged item from the run record whose next stage did not start or waits. The merge closed the issue of that item, so the issue list does not show it. Then it takes the oldest open `factory:go` issue that an allowed login opened, if the item of that issue is new, waits at a stage, or did not start its next stage. A new item gets the id `GH-<issue number>`. An item that waits for a person at decide or approve is checked again. If that run runs no other stage and the item still waits, the shift takes the next ready item in the same pass. While the clone has uncommitted changes to tracked files, the shift runs only the item of the branch that is checked out. A person answers decision cards on that branch, and decide commits the answers. An agent can also leave changes when its stage fails. Then the shift runs no item until a person commits or undoes them. A failed stage waits for a person, so the shift does not take that item. `tools/shift_task.py` registers the shift with Task Scheduler, to run every 30 minutes. With `--probe-issue N`, it also registers the drill runner as a second task. That task runs every 30 minutes, 15 minutes after the shift. Each turn runs the [live drills](DESIGN.md#guards-for-runs-with-no-person) that are due.

With `[crew] repository` set, the shift starts the card program after the line of the pass is in the shift log, also after a pass that failed and after a pass that started no item, but not while `STOP` exists. A line of a pass that ends in `nothing starts`, for the lease or for the day cap, is about the pass. The `crew:` line after it says what the card program did. The exit code of `shift` is the code of the pass, unless an error or an interrupt ends the command. [`crew`](#the-line-in-the-shift-log) gives the forms of the second line.

```bash
ontofactory shift --repo ../larkspur-erp
```

## crew

`crew` is the card program. One run reads the run record, [`factory-runs/lifecycle.json`](DESIGN.md#lifecyclejson), and writes one card for each item to the board of the [local Gitea server](configuration.md#the-local-gitea-server). A card is an issue in the repository `ontofactory/<name>` on that server, where `<name>` is [`[crew] repository`](configuration.md). A run writes what differs and nothing else: a card that equals the computed card costs no call.

With `[crew] repository` set, [`shift`](#shift) tries to start `crew` as a child process after each pass whose line it wrote and printed, but not while `STOP` exists. A person can start it by hand too.

```bash
ontofactory crew --repo ../larkspur-erp
```

A run needs three things:

- `[crew] repository` in the config of the branch that is checked out. With the key empty, `crew` prints `ontofactory crew: [crew] repository is empty: the card program is off` to stderr and exits with code 2.
- The token of the account `crew-board`, in the file `~/.ontofactory/gitea/crew-board.token` of the operator's [`gitea/` folder](configuration.md#operator-files), where `tools/gitea_setup.py` saves it. When the file is missing or cannot be read, or its text, without the white space at its ends, is not 40 lower-case hex characters, `crew` prints `ontofactory crew: no token of crew-board in <folder>: run tools/gitea_setup.py` to stderr and exits with code 2. `<folder>` is the path of the `gitea/` folder. The run then sends no call and writes no line to its log, and the text holds no part of the token, unless the path of the `gitea/` folder holds it.
- The 13 labels of the board on the repository, which `tools/gitea_setup.py` makes: one label `stage/<name>` for each of the 12 [stages](how-it-works.md#stages), and `needs/person`. By [the server's source](configuration.md#the-local-gitea-server), a label call with a name that the repository lacks gets the status 200 with that name dropped. So the run reads the answer, and a name that the call sent and that the answer lacks fails the item with `the server has no label <name>: run tools/gitea_setup.py`. A label that the card needs and carried when the run read the list, that the call did not send and that the answer no longer holds, fails no item: that is a person's change between the read and the call, and the next run adds the label again.

A run takes two leases and holds both until its work on the items ends: first the shift lease, `~/.ontofactory/shift.lease`, then the checkout lease of the repository. It holds no lease while it writes the run line to its log. While it holds the shift lease, a shift pass starts no item and a drill runner turn runs no drill. It holds the checkout lease so that no run of the factory is in progress on that checkout while it reads the run record. A run that finds a lease taken sends no call. While the [kill switch](configuration.md#operator-files), `~/.ontofactory/STOP`, exists, a run sends no call either: it looks for the file before it takes a lease and again before each call.

A run writes one file, its log. It writes nothing in the clone, in the run record or in the factory log, and it keeps no state file. Like each holder of the shift lease, it can make the lease file.

### The card

In this section, a stage is done when its status is passed or skipped. A human-lane item is an item whose route stage is done and whose route record names the human lane.

| Part | What it holds |
| --- | --- |
| Title | The item id and the item title, with one space between them. Each run of white space is one space, with none at the ends, and the text is cut at 255 bytes of UTF-8, on a character boundary. |
| Body | `item: <item id>` is always the first line, and a run finds the card of an item by it. Then come `GitHub issue: <URL>` and `GitHub pull request: <URL>`, each only when the run record holds that URL. Then comes `verified head: <commit>`, only while the verify stage has the status passed and the run record holds that commit. The last line is always `ontofactory crew writes this text, and writes it again when it differs. Put a note in a comment.`. |
| Stage label | Exactly one label `stage/<name>`, for the stage at which the item stands. A human-lane item stands at route. Each other item stands at the first [stage](how-it-works.md#stages) that is not done, or at smoke, the last stage, when each stage is done. So an item with no stage record stands at intake, and no card stands at observe. |
| `needs/person` | The card carries this label in four cases: the item is a human-lane item, the stage at which the item stands has the status failed, that stage is decide or approve and has the status waiting, or that stage has the status running. A run of the factory that died leaves the status running, and the shift passes over such an item until a person starts it again. A stage with another name that waits does not give the label, such as ci for a check or a stage that `STOP` or the day cap paused. A stage with no record does not give it, and neither does a failed stage after the stage at which the item stands. |
| State | Closed when each stage is done and the item is no human-lane item. Each other card is open. A restart drops stage records, so the card of a restarted item is open again. |

An item gets no card in two cases. Its id does not match `[A-Za-z0-9_][A-Za-z0-9_.-]*` in full, which gives `the item id is not of the form that the runner takes`. Or its title, its issue URL, its pull request URL, its route record or its metrics have another type than the run record gives them, which gives `the item has a field of the wrong type`. Each id that the runner takes or makes has that form, and a run record that a person edited can hold an item that gets no card. The run counts it as failed and sends no call for it. A Bend item gets a card as each other item does.

### The calls of a run

A run reads the list of the cards at most once, with `GET /repos/ontofactory/<name>/issues?state=all&type=issues` in pages of 50, up to the first empty page. Then it takes each item in the order of the run record and sends what differs. Each write is a call of its own, in this order:

| Call | When | Wanted status |
| --- | --- | --- |
| `POST /repos/ontofactory/<name>/issues` with the title and the body | No card has the line of the item. | 201 |
| `PATCH /repos/ontofactory/<name>/issues/<number>` with the state `open` | The card is closed and the computed state is open. | 201 |
| The same `PATCH` with the body and the version of the card that the run read | The body differs. | 201 |
| The same `PATCH` with the title | The title differs. | 201 |
| `POST /repos/ontofactory/<name>/issues/<number>/labels` with each label that the card needs and lacks | The card lacks a label that it needs. | 200 |
| `DELETE /repos/ontofactory/<name>/issues/<number>/labels/<label id>` | Once for each label of the card whose name starts with `stage/` or is `needs/person`, and that the card does not need. | 204 |
| The same `PATCH` with the state `closed` | The card is open and the computed state is closed. | 201 |

A status 409 for the body edit says that the version of the card is not the one that the run read. The item fails for this run, and the next run reads the card again. By the server's source, a body edit raises the version of a card, and a title edit, a label change and a state change do not. So a person's body edit between the read and the body edit of the run gives the 409, and a person's title edit, label change or state change in that time does not. The setup tool makes the stage labels exclusive. So the label call that adds the new stage label takes the old one off, and a move of the stage label alone costs one call.

### The run line and the exit code

A run that has its key and its token prints one line, the run line. The exit code goes with it.

| Run line | Exit code |
| --- | --- |
| `STOP is set: no call` | 0 |
| `the shift lease is taken: no call` | 0 |
| `the checkout lease is taken: no call` | 0 |
| `the run record cannot be read: <cause>: no call` | 1 |
| `the list of cards failed: <what>: no write` | 1 |
| `the list of cards ended: STOP is set: no write` | 0 |
| `the list of cards ended: the limit of 90 s: no write` | 1 |
| `<n> items: ...` with no failed item and no `ended at` part | 0 |
| `<n> items: ...` with no failed item and `ended at <item>: STOP is set` | 0 |
| Each other `<n> items: ...` line | 1 |
| `the run failed: <error type>` | 1 |
| `the log crew.log in <folder> cannot be opened: no call` | 1 |

So `STOP` after a failed item gives 1. Exit code 2 is for a run with no key or no token, whose text is on stderr.

The lines that end in `no call` are from a run that sent nothing. In `the run record cannot be read`, `<cause>` is the type and the text of the error, or `two items have the id <id>`. A run record that does not exist is a record with no item. `the log crew.log in <folder> cannot be opened: no call` is not in `crew.log`.

The lines that end in `no write` are from a run that did not get through the list of the cards. In `the list of cards failed`, `<what>` is the client's text for a call that failed, or it says what is wrong with a row of the list: `a row of the list is no object`, or `a row of the list has no usable <field>` for the first field that is wrong. When the server does not answer, a run ends so after one call. `the list of cards ended` is from a run that found `STOP` or reached 90 s while it read the pages.

`the run failed: <error type>` is from an error that no rule of the program names. The line gives the type of the error and not its text.

A run that got as far as the items prints `<n> items: <a> made, <b> changed, <c> as they were`, where `<n>` is the count of the items in the run record. These parts follow when they apply:

- `, <d> failed: <item> (<what>), <item> (<what>), <item> (<what>) and <k> more` names the first three failed items in the order of the run record. The log names each one.
- `; ended at <item>: <reason>; <e> items not done` is there when the run ended before it was through the last item.
- `; open cards with no item: #<number>, #<number>, #<number> and <k> more` names the three lowest numbers.

| Count | What it counts |
| --- | --- |
| made | The run created the card, and each call for the item got the wanted answer. |
| changed | The card was there, the run sent one write or more for it, and each got the wanted answer. |
| as they were | The card equals the computed card, and the run sent no call for it. |
| failed | A call for the item got an answer that is not the wanted one and not the status 401, or the item gets no card. The run sends no further call for the item and goes on with the next one. A failed item counts as failed only, also when the run created its card. |
| not done | The item at which the run ended, and each item after it. That item can have a part of its calls. The next run compares again and sends the rest. |

The five counts add up to `<n>`. `<what>` is `<METHOD> <path>: status <s>` for a refused call, a text that starts with `the answer to <METHOD> <path>` for an answer of another form than the wanted one, or the text of the rule that failed. `<reason>` is `STOP is set`, `the limit of 90 s`, `the server refused the token (status 401)`, or the client's text for a call with no answer. An item is named by its id. An item whose id is empty or no text is named `item <k>`, where `<k>` is its place in the run record, from 1. So is an item whose id is empty as a part of a line, such as an id that is only white space or only a NUL.

A call with no answer ends the run, and so does the status 401. By the server's source, 401 is the answer to an issue call or a label call with a token that the server does not know. The item at which a run ends is one of the items not done, also when the run created its card. It does not count as failed.

At a call of an item, each other answer that is not the wanted one fails that item only, the status 403 too. By the server's source, 403 is the answer to a write of an issue or of its labels with a token that lacks the scope for a write, and to such a write by an account without write access, and its cause can be one card. With a token that may read and may not write, each item that differs costs one refused call at each run.

A run starts no item and no call once 90 s have passed since its start. Each socket operation of a call has a limit of 10 s.

No line that a run prints or writes to its log holds the token of `crew-board`, unless the path of the operator's `gitea/` folder holds it. In the name of an item, in a `<what>`, in a `<reason>` and in the text of an error, the run replaces the token, and the form of it that a Basic header holds, with `***`. Then it makes the part one line and cuts it: the name of an item to 80 characters, each other part to 200. Each whole line of the [log](#the-log-of-the-card-program) goes through the same replacement once more before the run writes it, so a path of a call or a name of the repository folder that holds the token has `***` in its place there. `<folder>`, in `no token of crew-board in <folder>: run tools/gitea_setup.py` and in `the log crew.log in <folder> cannot be opened: no call`, is the path of the `gitea/` folder as it is, with no replacement and no cut. No line holds a header or the body of an answer. When the command catches an error while loading the config file, it prints the text of that error with no replacement and ends before a run starts.

### The log of the card program

The log is the file `~/.ontofactory/gitea/crew.log` of the operator's [`gitea/` folder](configuration.md#operator-files). A run opens it for append and does not make the folder. Each line starts with the UTC time, to the second, and the name of the repository folder:

| Line | Written for |
| --- | --- |
| `<time> <folder name>: <METHOD> <path> <status>` | Each call of the list |
| `<time> <folder name>: <METHOD> <path> <status> for <item>` | Each call of an item |
| `<time> <folder name>: failed for <item>: <what>` | Each failed item, when it fails |
| `<time> <folder name>: run: <run line>` | Each run that has its key, its token and its log, also a run that sends no call |

Where the name of the repository folder or the path of a call holds the token of `crew-board`, or the form of it that a Basic header holds, a line has `***` in its place. But for that replacement, the folder name goes into a line as it is, so a folder name with a line break gives two lines. The path is the path of the call with its query, so each call line names the repository on the server. The status of a call with no answer is `-`, and so is the status of a call that ended with an error of another kind than the client's. A call that the run did not send has no line. A run writes the line of a call after the call ended and before it starts the next call. So a run that the shift ended at its limit leaves the lines that it wrote. The call that was in progress then has no line, and such a run can lack its run line. So can a run that a person interrupts, and the call that was in progress then has no line.

When the line of a call or of a failed item cannot be written, the run sends no further call and ends with `the run failed: <error type>`, which is `the run failed: OSError` for a full disk. When the run line cannot be written, the printed line and the exit code stay as they are.

### The line in the shift log

A run by hand gets no line in the shift log. A run that the shift started gets one, unless the shift is interrupted before it writes that line or cannot write it. The shift writes the line of the pass first. Then it starts `crew`, waits for it for 120 s at most, writes `<time> <folder name>: crew: <line>` to the shift log and prints `crew: <line>`. It starts the child with `PYTHONUTF8=1` in its environment, with the null device as its input and, on Windows, with no console window. `<line>` is one of these:

| `<line>` | When |
| --- | --- |
| The last line that is not empty in the last 65,536 bytes of the child's output, with each run of white space as one space, cut to 500 characters | The child ended in time and printed a line. After a run this is the run line. After exit code 2 it is the text on stderr, such as `ontofactory crew: no token of crew-board in <folder>: run tools/gitea_setup.py`. |
| `exit code <n>, no output` | The child ended in time and printed nothing. |
| `ended at its limit of 120 s` | The child did not end in time. The shift kills it, and its leases end with it. |
| `could not run: <error type>` | The call that starts the child, waits for it and reads its output raised an error. After an error of the wait or of the read the child did start, so the card program may have run. |

When the shift cannot write or print that line, it prints `crew: its line was not written to the shift log or was not printed: <error type>` to stderr. When it cannot write or print the line of the pass, it ends with that error and does not start `crew`.

### What a person can change on the board

A run computes each card from the run record again and writes what differs. So these changes of a person do not stay:

- The body. A run writes the computed body again when the two differ. The last line of each body says so and tells a person to put a note in a comment.
- The title. A run writes the computed title again when the two differ. By the server's source, each such title edit adds a comment to the card.
- A label whose name starts with `stage/`, and the label `needs/person`. These names are the card program's. A run takes each such label off a card, but for the ones that the card needs. A label with another name stays.
- The state. A run writes the state that it computes. So a person who closes a card that the run computes as open sees it open again after the next run.

A run finds the card of an item by the first line of the body. A person who changes that line cuts the card off from its item, and the next run makes a second card for the item. The run line names the first card as an open card with no item while it is open. No line names it once it is closed. A body that a browser saved with `\r\n` line ends is still found.

An open card with no item is an open issue that is the card of no item of the run record, and that carries a label whose name starts with `stage/` or has a body whose first line starts with `item: `. That is a card whose first line a person changed, the second card of an item, or the card of an item that the run record no longer holds. Where two cards have the same first line, the one with the lowest number is the card of the item. A run names no closed issue, and no issue of a person that has no `stage/` label and no such first line.

[The local Gitea server](configuration.md#the-local-gitea-server) lists the limits of the card program.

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
- The [diff reviewer](configuration.md#rules) reported a finding in block mode.

A refusal that stops verify, such as a test-integrity refusal, adds nothing to the count. A move to the proof lane adds nothing either. The count shows how often the fix agent's report and verify disagree. Both counts cover the last verify loop only.

```bash
ontofactory metrics --router --repo ../larkspur-erp
```

For the local Python/Bend comparison, use the [campaign driver](getting-started.md#try-bend-in-a-dedicated-sandbox) from the trusted factory checkout, not `metrics`. The guide explains the output directory and optional RDF interpreter.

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

`replay` recomputes an item's decision lines in the [factory log](how-it-works.md#the-factory-log) and prints `<seq> match` or `<seq> MISMATCH <detail>` for each line. It reads the log, repository Git objects and the untracked `.ontofactory/upstream/` snapshot. A Bend verification decision also needs the archived operator evidence and receipt commit. Replay never calls GitHub, Decision-1.1, the kernel or an agent, and leaves the working tree as it found it. Run it from the factory commit given as `--at`. In normal replay mode it exits 0 only when every line matches. A match verifies that historical decision, not the current candidate.

- `--lean` prints the lean factory's verdict for each line instead.
- `--graph FILE` and `--ontology FILE` recompute with a saved code graph or ontology in place of the ones replay builds.
- `--agents` recomputes the item's agent lines instead of its decision lines. An agent line matches when its `deployment` is the deployment that its role names in the config of the line's commit (`[engine] models`, else `model`). For a counted call, the model that its events report must be the same deployment. This comparison expects the events to report the deployment's name, as they do when a deployment has the name of its model. A line written before per-role models has no `deployment` and is a MISMATCH. `--agents` takes no `--lean`, `--graph` or `--ontology`.

```bash
ontofactory replay --repo ../larkspur-erp --record ../larkspur-erp/factory-runs/attempts.jsonl --item LFS-1 --at "$(git rev-parse HEAD)"
```

## check

`check` runs the seven check rules of verify on the change between two commits (full SHAs), for an item in a lane, and prints each rule's verdict and findings. It exits 1 when a rule fired and never calls GitHub. `--graph` and `--ontology` work as they do for `replay`. A rule that does not apply to the lane passes.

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
