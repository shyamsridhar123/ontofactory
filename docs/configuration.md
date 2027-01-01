# Configuration

Python-only projects need no Bend settings or images. [Bend enrollment](#bend-enrollment-and-backout) makes native verification mandatory for named items. It does not enable delivery. The target's `[ci]`, `[approval]`, `[deploy]` and `[smoke]` settings cannot authorize a Bend release.

Each target repository has `.ontofactory/config.toml`. Every key has a default. An unknown section or key is an error. The Larkspur sandbox uses:

```toml
[project]
app_package = "larkspur"
github = "shyamsridhar123/larkspur-erp"
default_branch = "main"
protected_paths = ["sandbox/", "tests/smoke/run.py", "tests/smoke/observe.py"]
github_app = true

[ontology]
doctype_sources = ["larkspur", ".ontofactory/upstream/erpnext", ".ontofactory/upstream/frappe-core"]
modules = ["Selling", "Stock", "Setup", "Accounts", "Core", "Larkspur"]
code_paths = ["larkspur"]
graph_paths = ["larkspur"]

[engine]
command = "../ontofactory/.tools/claude/2.1.295/claude.exe"
model = "claude-opus-5"
max_turns = 60
cell = true
day_cap_usd = 20.0
usd_per_mtok = [5, 6.25, 0.5, 25]

[router]
backend = "md1"

[rules]
router-downgrade = "block"

[tests]
command = "bash sandbox/test-app.sh"
trusted_command = "bash sandbox/test-app.sh --module {module} --test {name}"
reset_command = "bash sandbox/test-app.sh --drop"

[ci]
command = "bash sandbox/test-app.sh"

[deploy]
command = "bash sandbox/deploy.sh"
good_command = "bash sandbox/deploy.sh --good"
rollback_command = "bash sandbox/deploy.sh --rollback"

[smoke]
command = "bash sandbox/smoke.sh"

[approval]
approver = "sandbox-operator (simulated Larkspur approver)"
card_approvers = ["sandbox-operator"]

[intake]
allow = ["shyamsridhar123"]

[tools]
graphify = "../ontofactory/.tools/graphify/Scripts/graphify.exe"
crosshair = "../ontofactory/.tools/verify/Scripts/crosshair.exe"
```

| Section | Key | Default | Meaning |
| --- | --- | --- | --- |
| `[project]` | `name` | the folder name | The project name in the approval comment, and in `lifecycle.json` when `github` is empty |
| | `github` | empty | `owner/repo` |
| | `app_package` | empty | The app under change, such as `larkspur` |
| | `default_branch` | `main` | The branch items start from and merge into |
| | `protected_paths` | empty | Paths implement and fix may not change; a trailing `/` names a folder |
| | `github_app` | `false` | The factory acts as its [GitHub App](DESIGN.md#guards-for-runs-with-no-person): gh and git push use an installation token from the App's key in [`~/.ontofactory/github-app/`](#operator-files). An SSH origin is refused |
| `[ontology]` | `adapters` | empty | The adapters to use, in order. When it is empty, each adapter whose own keys are set is used |
| | `code_paths` | empty | Source folders the ontology build reads for handlers, controllers, custom fields and spec targets |
| | `graph_paths` | empty | Source folders for the code graph |
| | `money_fields` | empty | `"Entity.fieldname"` of fields R-MONEY treats as money besides fields of semtype money or percent |
| | `framework_packages` | empty | Top-level packages that B1 and R-ACCESS count as the framework, besides the adapters' own |
| | `access_calls` | empty | Dotted functions that check access; R-ACCESS flags a changed function that calls one |
| | `inferred` | empty | Snapshots of [Auto Ontology's facts](DESIGN.md#auto-ontologys-inferred-facts) that [`infer normalize`](commands.md#infer) writes; the build applies them with the decisions in `.ontofactory/inferred/decisions.jsonl` |
| | `doctype_sources` | empty | Frappe adapter: folders with `*/doctype/<name>/<name>.json`, or single DocType files |
| | `modules` | empty (all) | Frappe adapter: the Frappe modules to keep |
| | `role_maps` | empty | Django adapter: `module:function` or `module:NAME` entries whose value is a dict literal of role to table names |
| | `transition_decorators` | empty | Django adapter: dotted decorators that mark a state transition, besides `django_fsm.transition` |
| | `catalogs` | empty | SQL adapter: catalog snapshots that [`catalog dump`](commands.md#catalog) writes, such as `.ontofactory/catalog/shop.json` |
| | `tables` | empty (all) | SQL adapter: globs over `<table>` or `<schema>.<table>`; only matching tables and views become entities |
| `[router]` | `backend` | `auto` | `auto`, `md1`, `local` or `rule` |
| | `act_threshold` | 0.70 | A choice question is decided at this top probability |
| | `noul_yes`, `noul_no` | 0.80, 0.20 | A yes or no question is decided at or beyond these |
| `[pdd]` | `specs_dir` | `specs` | Where item specs live |
| | `max_fix_attempts` | 3 | Python fix attempts per verify; for Bend, the operator records the repair allowance for the approved contract, and a restart does not replenish it |
| | `bend_items` | `[]` | Explicit item IDs that require Bend. Enrollment is not inferred from a proof file. See [the v1 contract](bend-manifest.md). |
| `[tests]` | `command` | this interpreter's pytest | Repository tests on the Python path. The default runs this interpreter with `-m pytest -q -p no:cacheprovider --color=no -o xfail_strict=true`. `-o xfail_strict=true` overrides the repository's own setting, so a test marked xfail that passes fails the run, unless its marker sets `strict=False`. For Bend, leave all three `[tests]` commands unset; the gate runs isolated pytest itself. |
| | `trusted_command` | this interpreter's pytest | One trusted-boundary test: `{test}` is its id, `{module}` the dotted module of its file and `{name}` its last `::` part. The default is the `command` default with the test id at the end |
| | `reset_command` | empty | Runs before and after a test run at the base, so the base gets a fresh test environment |
| | `pass_env` | empty | The names of variables from the factory's environment that the four `[tests]` commands also get when the runner starts them. Prove with `[engine] cell` off gets them too. Without a name here, these commands get only the system variables that the engine keeps, such as `PATH`, `TEMP` and the home folder. See [the commands' environment](DESIGN.md#where-agent-written-code-runs) |
| | `heldout_paths` | empty | Held-out tests, with `[engine] cell` on only. Give ASCII paths from the repository root, with `/` between folders and no `:`, `\`, `*`, `?` or `[`. No part may end in `.` or a space. A trailing `/` names a directory. A path that matches no file hides nothing. Do not give a short Windows name such as `HELDOU~1/`, a single `conftest.py` or a trusted-boundary test of a spec. The default `command` still loads the first two. Verify runs the third before the held-out tests, and a failure there reaches the fix agent. When you name a single file, let `.gitignore` cover `__pycache__`, because the copies can take the file's bytecode from there. The copies of the checkout in the agent cell and the prove cell leave these paths out, and implement and fix may not change them, also where a path holds a repository of its own. If a symbolic link or a Windows junction elsewhere in the checkout gives a file here a second path, the copies leave out that path too. They also leave out a file in the place of a folder that you name here. The factory's commits leave out each change under these paths, also a repository of its own there that has no commit yet and a link or a file in the place of a folder. Do not leave a change staged there: each stage that commits refuses it, and so does verify before it runs a test at the base. When verify runs a test at the base, it keeps your unstaged change to a tracked file there. The test-integrity check compares only commits there, so it does not refuse your uncommitted changes. Code that `[deploy]` or `[smoke]` runs can leave a change there too, and so can a verify that was killed. So look at `git status` before the next run. If code that verify runs on the host changes a file under these paths, verify puts it back and fails for a person, with `heldout_command` or without it, and names the files that it could not read or put back, up to 400 characters of names. A file that it cannot read stays as it is. A linked folder inside these paths is not held out, whether by a link or by a Windows junction. Verify removes a new link to a folder, and the files behind it stay. If a link is in the place of a file that changed, verify leaves the link and names it. A path here can itself be a link. If that link, or a second link on its way, leads to another folder later, verify changes nothing in that folder. Do not let a path here lead to a folder in the checkout. The copies leave that folder out too, and so does the text that the diff reviewer gets. But the default `command` runs the tests in it, and a commit takes a change in it. After `heldout_command`, verify makes a link here again when the command removed or changed it. It cannot do that for a Windows junction. It also leaves a folder in the link's place as it is when a file there has the name of a file behind the link, because that file can be yours. In both cases verify names the link and fails for a person. The list of protected paths in a prompt does not name these paths. A prompt shows the default `command` without the `--ignore` options that name them. If you set `command`, a prompt shows it exactly as you wrote it. If you commit a new or changed held-out test on an item's branch, verify can run it alone before `heldout_command`, and a fix prompt can name it with its result. Put it on the default branch instead, both on GitHub and in the local checkout. An item's branch that exists already does not get it until you merge the default branch into it. When an agent's copy holds `.ontofactory/config.toml`, the agent can read these paths and `heldout_command` there. Put nothing in either that tells what the tests check. The `command` default passes `--ignore` for each path. A pytest `testpaths` pattern such as `tests/*` that matches a held-out folder makes pytest collect it all the same. A `command` that you set must leave these paths out too, because its output goes to the fix agent. Keep them out of `[ontology] code_paths` and `graph_paths` too, because the brief and the impact text come from those folders. Verify runs the repository tests on the host, outside the cells, and the code that agents wrote can read these files there. That code can also put Python bytecode there, which verify does not compare and `heldout_command` can load |
| | `heldout_command` | empty (none runs) | Held-out tests, with `[engine] cell` on only. Verify runs this command once, after the fix loop passes, with the repository as the working directory and the `pass_env` variables. It runs for each item, so a test for one item's new code also fails the other items that have the test but not that code. It also gets `PYTHONDONTWRITEBYTECODE=1`, so Python writes no bytecode next to a held-out file. Python ignores that variable when it runs with `-I` or `-E`, so give such a command `-B`. If a file under `heldout_paths` changed during verify, verify puts it back and fails for a person, and the command does not run. Verify also puts the file back when it fails, stops or breaks first, or when you press Ctrl-C, so a retry starts from your file. A failure of the command fails verify for a person, and no fix attempt follows. The last lines of the output go to the stage evidence, and none of it goes into a prompt. After the command, verify puts back what it wrote or changed in the checkout, also when you press Ctrl-C while it runs. First each `.gitignore` gets its content from before the command back, and each new `.gitignore` goes, so that git ignores what it ignored before. Where the file system ignores case, as on Windows, this includes a name in another case, such as `.GITIGNORE`, because git reads it too. This step skips each nested repository and each folder that the runner could not read before the command. Then verify puts back the rest. Then, unless you pressed Ctrl-C, a `held-out` line in the [factory log](how-it-works.md#the-factory-log) records the exit code and the test counts. If verify cannot read a path or put it back, for example because another process holds the file open, the clean-up stops there. It also stops when a link is in the place of an ignored folder that held a `.gitignore`. In both cases it still puts back your uncommitted files where it can. Verify still writes the line, and then fails for a person and names the paths that it finds still changed, up to 400 characters of names. A `.gitignore` that is not back can hide more. So before a retry, put these paths right and look at `git status`, because the next commit can take what is left. A process that the command starts and leaves running can write in the checkout after the clean-up, and verify can miss that. So make the command wait for each process that it starts. The clean-up leaves the run record's folder, `factory-runs/`, as it is, and outside `heldout_paths` it does not see into a nested repository. No agent copy takes those files. A commit takes a new file in `factory-runs/` when `.gitignore` does not cover that folder, so have the command write its reports elsewhere. Ignored files outside `heldout_paths` and `[project] protected_paths` stay, because no agent copy or commit takes them. Bend verification does not run it, but its own run of the repository tests can include held-out tests that you committed |
| `[engine]` | `command` | `claude` | The pinned Claude Code binary |
| | `model` | empty | The Foundry deployment of each agent role that `models` does not name. The engine refuses a call that has no deployment |
| | `models` | empty | A table under `[engine.models]` that gives an agent role its own Foundry deployment, such as `fix = "<deployment>"`. A role is the name of a prompt template in `engine/prompts`, such as `plan`, `implement`, `fix` or `review_intent`. The config does not load with an unknown role, with an empty deployment, or with a role left out while `model` is empty. The role of the [diff reviewer](#rules) is `review_diff`, so with `model` empty the table must name it too. An item that started before the table named `review_diff` then fails at its agent calls, because they read the config at the item's commit. For each agent call, the runner reads `model` and `models` from the config at the commit that the call's agent line names, as routing reads the config of the base. That commit is the base that the item's branch starts from, until a line names a later commit on the branch, such as a push. The runner's commits stage all changed files. So commit a config change before a run: an uncommitted change can go into a commit on the item's branch, and it takes effect when a line names that commit. When that config names no deployment, the call uses the working tree's `model` and its line records no `deployment`, so `replay --agents` reports the line of a counted call as a MISMATCH. Each agent line records the deployment of its role as `deployment`, and [`replay --agents`](commands.md#replay) recomputes it. In the agent cell, the model gateway passes each deployment that `model` and `models` name and each deployment that a call asked for. It meters all of them at the one `usd_per_mtok` |
| | `max_turns` | 60 | Turns per agent call |
| | `cell` | `false` | Runs each agent call in the [agent cell](DESIGN.md#where-agent-written-code-runs) with no credential and only the model gateway for network access. Selects the offline prove cell for local Python proofs. Bend authoring requires this setting; Bend verification always uses its independent checker. |
| | `day_cap_usd` | 0 (no cap) | An agent call starts only while the agent calls of the UTC day cost less than this. The cost is Claude Code's estimates. In the agent cell, it is the model gateway's meter when that is more. A refused call makes its stage wait, and a later run resumes the stage. A refused [diff reviewer](#rules) call in `shadow` mode is the exception: verify goes on without that call. The [shift](commands.md#shift) needs it |
| | `usd_per_mtok` | empty (no meter) | The agent cell: the deployment's prices in US dollars per million tokens of input, cache write, cache read and output, as four numbers such as `[5, 6.25, 0.5, 25]`. The model gateway meters each reply at these prices. Once the UTC day's metered cost reaches `day_cap_usd` plus 10 USD, one call's budget, the gateway refuses each model call. The shift needs it in the agent cell |
| `[ci]` | `command` | empty (Actions) | The [check cell](DESIGN.md#guards-for-runs-with-no-person). It runs on a clean checkout of the head that an item pushed, the App posts the result as the `factory-ci` check run, and the ci stage decides on it alone. It needs `[project] github_app`. The command gets only the system variables that the engine keeps, such as `PATH`, `TEMP` and the home folder, because its output is public |
| `[deploy]` | `command` | empty (skipped) | The deploy command |
| | `good_command` | empty | The [release guard](DESIGN.md#guards-for-runs-with-no-person). After smoke passes, it marks the running release as the last good one |
| | `rollback_command` | empty (no guard) | The release guard. After smoke fails, it deploys the last good release again, and smoke runs on it. The smoke stage still fails |
| | `pass_env` | empty | As `[tests] pass_env`, for the three `[deploy]` commands. A name here does not reach the tests or the smoke command |
| `[smoke]` | `command` | empty (skipped) | The smoke command |
| | `pass_env` | empty | As `[tests] pass_env`, for the smoke command |
| `[approval]` | `approver` | empty (a person approves) | A simulated approver for a sandbox |
| | `card_approvers` | empty (any name) | Names an `Approved by:` line must start with |
| `[intake]` | `allow` | empty (no filter) | GitHub logins. The runner takes an issue only when it has the `factory:go` label, and logins in this list opened it and put the label on. The shift needs it |
| `[tools]` | `graphify`, `crosshair` | empty | Tool paths; a relative path is relative to the repository root, a bare name is looked up on PATH |
| `[crew]` | `repository` | empty (off) | The name of this repository on the [local Gitea server](#the-local-gitea-server), in the organization `ontofactory`. `tools/gitea_setup.py` makes the server, the accounts and the repository. The name has letters, digits, `.`, `_` and `-` only. It starts with a letter, a digit or `_`, and it has at most 100 characters. It needs `[engine] cell = true`, because outside the [agent cell](DESIGN.md#where-agent-written-code-runs) an agent runs on the host, where the token files are. With it set, a run starts only while `gitea/token-digests` in the [operator's folder](#operator-files) holds a digest. Without one, `ontofactory run` and `plan` refuse the run with exit code 2, and an `ontofactory shift` pass that takes an item fails with the refusal in the shift log. `run --incident` is refused before it opens its issue, and `run --lane` before it changes the lane. With the key set, [`ontofactory crew`](commands.md#crew) writes one card for each item of the run record to the issues of that repository, and `ontofactory shift` starts it after each pass while `STOP` does not exist. With the key empty, the shift does not start it, and `ontofactory crew` ends with exit code 2 |

On the Python path, with `trusted_command` set, verify refuses a run at the base until `reset_command` is set too. Otherwise the base would reuse the test site that the head's run migrated.

## Bend enrollment and backout

Start with one item in a dedicated checkout. In the operator's `~/.ontofactory/bend-enrollment.json`, map the absolute checkout path to item IDs, for example `{"/work/discount-sandbox": ["SALE"]}`. Provision each checkout used for direct verification, including CI, from trusted operator state. The target can add obligations and enable the required authoring cell in its TOML:

```toml
[pdd]
bend_items = ["SALE"]

[engine]
cell = true
```

Editing TOML cannot remove a protected obligation. A stray `bend.json` is not enrollment; deleting an enrolled manifest fails verification. A checkout containing Bend work cannot run the legacy Python prover for another item.

Provision the agent cell for `plan` and `run`. Keep the registry, `~/.ontofactory/bend-state/` ledger and credentials outside the candidate's reach. Leave `~/.ontofactory/bend-release.json` absent for a verification-only pilot. Installing, enrolling and running `prove --ci` do not deploy anything. See the [manifest and approval contract](bend-manifest.md) and [release policy](bend-release.md) before enabling another item or a destination.

To back out, stop taking new pilot items. Reconcile any pending merge or provisional deployment, then close outstanding delivery PRs or revoke their App checks before withdrawing release policy or credentials. Keep enrollment, approval history, failed results and journals intact. Do not retry failed Bend work as Python or in an unenrolled copy. Unrelated Python-only projects can continue unchanged.

For a toolchain upgrade **or rollback**, review the exact image pins and rerun the full [local corpus](evaluations/bend-campaign-protocol.md) using the [campaign command](getting-started.md#try-bend-in-a-dedicated-sandbox) before trusting new results. A previously good image or report is not a fresh run. Retain the old evidence and hold expansion if a required check is missing or a negative control passes. Live model use, hosted review and sandbox release still require separate authorization.

## Adapters

The ontology names no framework. An adapter reads one framework's declarations into it: entities, fields, roles, events and entry points. Each adapter owns some `[ontology]` keys, and setting one of them turns that adapter on. The Larkspur config sets `doctype_sources`, so it uses the Frappe adapter with no `adapters` key.

The adapter also gives the words that agents read. With the Frappe adapter, the brief says DocTypes, the impact text names `DocType:` ids, and a check finding says submittable, `no_copy` and `allow_on_submit`. With the Django adapter, the brief says Models and the impact text names `Model:` ids. With no adapter, or with the SQL adapter alone, the text uses neutral words such as Entities and lockable.

| Adapter | Keys it owns | Reads |
| --- | --- | --- |
| `frappe` | `doctype_sources`, `modules` | DocType JSON, `fixtures/custom_field.json`, literal `create_custom_fields` calls under `code_paths`, `hooks.py` doc_events and controllers |
| `django` | `role_maps`, `transition_decorators` | Model classes, their fields and Meta, signal receivers, `save`, `delete` and `clean` overrides, transitions, URL names, router basenames and role maps, all under `code_paths` |
| `sql` | `catalogs`, `tables` | The tables, views, columns, keys, triggers and grants of committed catalog snapshots |

The Django adapter reads Python with `ast`. It never imports Django or the project, so the factory needs neither installed. This config reads InvenTree 1.7.5, whose source root is `src/backend/InvenTree`:

```toml
[ontology]
adapters = ["django"]
code_paths = ["src/backend/InvenTree"]
graph_paths = ["src/backend/InvenTree"]
framework_packages = ["djmoney", "mptt", "django_fsm"]
access_calls = ["users.permissions.check_user_role", "users.permissions.check_user_permission"]
role_maps = ["users.ruleset:get_ruleset_models"]
transition_decorators = ["generic.states.inventree_transition"]
```

A Django model is an entity keyed `<app_label>.<Model>`, such as `order.SalesOrder`. Its table is `Meta.db_table`, else `<app_label>_<model>`. A field's semtype comes from its field class, followed through the project's own field classes: a djmoney `MoneyField` is money and adds a `<name>_currency` field, and a field that a transition names in `field=` is a status. Each name in a role map grants `canRead` and `canWrite` on the entity whose table, or `<app_label>_<model>` name, it is. A statement that changes the role map after the dict is built is skipped with a warning.

The SQL adapter reads a database through a catalog snapshot, never through a connection. Run `ontofactory catalog dump` to write the snapshot, and commit it. This config reads the fictitious Cedar Ridge database of the tests, and applies the Auto Ontology facts that [a harvest](../tools/autoontology/README.md) found in it:

```toml
[ontology]
adapters = ["sql"]
catalogs = [".ontofactory/catalog/cedar_ridge.json"]
inferred = [".ontofactory/inferred/autoontology.json"]
```

A table is an entity keyed by its name, such as `ORD_HDR`. A declared foreign key links its column to the table it references. A trigger is an Event such as `ORD_HDR.before_update`. With a code adapter also on, list `sql` after it: a table attaches to the entity whose `table` prop names it, and the build warns of each column with no field and each field with no column.

## Rules

`[rules]` gives one of three modes to each of the 11 rule ids. `block` acts on the rule. `shadow` only logs it. `off` drops it and writes no line. `[rules]` also holds the mode of the [diff reviewer](how-it-works.md#verification), `review-diff`.

| Rule | Default | In `block` mode |
| --- | --- | --- |
| `router-escalation` | block | A router lane above the [keyword lane](how-it-works.md#routing) sets the lane |
| `strictest-path-abstention` | block | A router abstention above the keyword lane sets the lane |
| `router-downgrade` | shadow | A router lane below the keyword lane sets the lane |
| `brief-impact` | block | Agents other than the diff reviewer get the ontology brief, and the impact text where the prompt has a slot for it. In `shadow` or `off` they get neither. |
| `B1`, `B2`, `B3`, `R-COPY`, `R-MONEY`, `R-ACCESS`, `R-GUARD` | shadow | A [rule that fires](commands.md#check) fails verify, and the fix agent gets its findings until it stops firing or `max_fix_attempts` runs out. No head with a failing `ontofactory/check` status is pushed. |
| `review-diff` | shadow | The diff reviewer's findings fail verify, and the fix agent gets them until the reviewer reports none or `max_fix_attempts` runs out. A review with no verdict fails verify for a person. |

On the Python path, the diff reviewer is a separate agent that reads the item's diff. Unless `review-diff` is `off`, verify calls it after `ontofactory check` each time no check rule in `block` mode fires. That is one more agent call each time, in `shadow` mode too.

A diff of more than 200,000 characters gets no call and no verdict. The factory log records a review with no verdict as verdict `unknown`. In `shadow` mode verify goes on without the call once the item's agent calls cost 60 USD. In `shadow` mode it does the same while `STOP` or the day cap refuses the call. In `shadow` mode too, a reviewer call that [stops the run](DESIGN.md#agent-fences) fails verify, as for any agent call. So does a call that changes a file that the [path guard](how-it-works.md#limits) sees.

When `block` fails verify for a review with no verdict, run the item again, set `review-diff` to `shadow`, or split the change. Before you set `block`, judge the shadow findings of at least 10 items in the [factory log](how-it-works.md#the-factory-log) and record the share that was real.

## Environment variables

| Variable | Needed for |
| --- | --- |
| `ANTHROPIC_FOUNDRY_RESOURCE` | The engine: the bare name of the Foundry resource |
| `ONTOFACTORY_ENGINE_TENANT` | The engine: the tenant az's default account must be in |
| `ONTOFACTORY_DECISION_ENDPOINT` | Decision-1.1: the https endpoint; with backend `auto` it selects Decision-1.1 |
| `ONTOFACTORY_DECISION_DEPLOYMENT` | Decision-1.1: the deployment name |
| `ONTOFACTORY_DECISION_TENANT` | Decision-1.1, optional: the tenant for `az account get-access-token --tenant` |
| `ONTOFACTORY_DECISION_API_KEY` | Decision-1.1, optional: an `api-key` header in place of an az token |
| `ONTOFACTORY_DECISION_TIMEOUT` | Decision-1.1, optional: the request timeout in seconds (default 20) |
| `ONTOFACTORY_DB_PASSWORD` | `catalog dump` with a `docker-postgres` or `docker-mysql` DSN, optional: the database password, which reaches the container as `PGPASSWORD` or `MYSQL_PWD` and is never printed |
| `ONTOFACTORY_BEND_BASE` | Bend verification: in detached CI, the full, distinct ancestor commit from the trusted CI event. Otherwise the gate uses the merge base with the local default branch. |
| `ONTOFACTORY_BEND_PYTHON_IMAGE` | Operator override for the Bend application test image, by full immutable `sha256:` ID. This is not a checker/compiler override. |

## Operator files

The operator's files are in `~/.ontofactory/`, outside every repository. Do not commit them.

| File | What it holds |
| --- | --- |
| `operator.env` | `NAME=value` lines for the variables above. A process that did not start from the operator's shell, such as a [scheduled shift](commands.md#shift), gets its variables from this file. A variable that the environment sets wins |
| `STOP` | The kill switch. While it exists, the shift starts nothing, a run starts no stage, no agent call starts, and the drill runner, `tools/drill_runner.py`, runs no drill. A stage whose agent call it refused waits, and the next run after you remove `STOP` resumes that stage. A refused [diff reviewer](#rules) call in `shadow` mode is the exception: verify goes on without that call. A smoke stage that already runs still rolls back. The card program, [`ontofactory crew`](commands.md#crew), sends no call to the [local Gitea server](#the-local-gitea-server) while `STOP` exists: it looks for the file before it takes a lease and again before each call. When a live drill fails, the drill runner adds the drill's output to `STOP`, and makes the file when it does not exist. Read the output and fix the cause before you remove `STOP`. The drill runner runs that drill again on its first turn after you remove `STOP` |
| `github-app/` | The App's `app.json` and its private key, which `tools/github_app.py` saves |
| `cell/` | The [model gateway](DESIGN.md#guards-for-runs-with-no-person)'s log, `log/gateway.jsonl`, and its token while an agent call runs. Each line of the log holds the token counts and the cost of one reply. The day cap reads the log, so do not edit or delete it |
| `gitea/` | One token file for each role account of the [local Gitea server](#the-local-gitea-server), such as `crew-sync.token`, which `tools/gitea_setup.py` saves. `crew-owner.password` is the first password of the account for a person. Delete that file after the first sign-in. `token-digests` holds the sha256 of each token, which the runner reads in place of a token. `crew.log` is the log of the card program, [`ontofactory crew`](commands.md#the-log-of-the-card-program). A run of that program adds one line for each call that it sends, one line for each item that fails and one line for the run, unless it is interrupted or killed first or cannot write the line. A run with the key empty or with no token adds no line, and the program does not make the folder. A line break in the name of the checkout folder splits each line that a run on that checkout adds |
| `shift.log`, `drill.log`, `shift.lease` | `shift.log` has one line for each shift pass. With `[crew] repository` set, a pass adds a second line, `<time> <folder name>: crew: <line>`, for the [card program](commands.md#the-line-in-the-shift-log) that it starts. While `STOP` exists it starts none and adds no second line. A pass that is interrupted before it writes that line, or that cannot write it, adds none either. Neither does a pass that cannot write or print its first line. `drill.log` has one line for each drill that the drill runner runs or skips for its config key. It also has one line for each turn that has a drill due but runs none, because `STOP` exists, a shift or a run of the card program holds the lease or an agent call runs. In both cases of a held lease, the line says that a shift holds the lease. `shift.lease` is the lock that lets one shift, one drill runner turn or one run of the card program work at a time |

## The local Gitea server

`tools/gitea_setup.py` sets up one Gitea server on this machine, and on it the repository that `[crew] repository` names. It starts one container, `ontofactory-gitea`, from the upstream image `gitea/gitea`, which the tool pins by its digest. The server listens on `127.0.0.1:3900`. It uses SQLite, and its data is in the Docker volume `ontofactory-gitea-data`. The tool needs Docker and git.

```bash
python tools/gitea_setup.py --repo ../larkspur-erp
python tools/gitea_setup.py --repo ../larkspur-erp --check
```

`--repo` is the checkout whose `.ontofactory/config.toml` sets `[crew] repository`, and the default is the current folder. The first command makes the server, the accounts and their tokens, the organization `ontofactory`, the repository, the teams, the rule on `main` and the 13 labels of the board. When the repository on the server has no `main` yet, the tool pushes it with the token of `crew-sync`. The commit comes from the checkout's `origin/` ref for `[project] default_branch`, and the tool runs no fetch first. Before that push the tool reads the repository with each role token. When the server refuses a token, the tool pushes nothing and names each refused role, so that you can delete those token files and run the tool again. It prints no token, no password and no key. The exit code is 0 after the line `done` and 1 after a `FAIL` line. An option that the tool does not know ends it with the usage text and exit code 2.

The second command makes no part of that setup. When the container does not run or a token file is missing, it stops and tells you to run the tool without `--check` first. It also stops when `token-digests` does not give the sha256 of each of the four tokens, because the runner knows a role token only by a sha256 that it read from that file. A run without `--check` writes that file again from the token files. When you do not know what changed the file, delete the role token files first, so that the run makes new tokens. After these tests the second command makes its admin token and then starts the 15 checks on the running server, with a scratch repository for the checks that write. It runs no check when it cannot make that token, and only the check that deletes the admin tokens when the first call with that token fails. When it cannot get the scratch repository ready, each of the nine checks that use it gets a line with `FAIL not run` and the cause. One check reads the repository of `[crew] repository` itself: its rule on `main`, that it is private, that it has `main`, that `main` is its default branch, and that the default target branch of its pull requests is `main` or not set. That check also fails when the rule has a team in its merge list or in its approvals list, or a bypass list. The tool prints one line for each check that ran, and its last line is `PASS`, or `FAIL` with what failed.

The tool makes the container with these eight settings. It passes each key as a `GITEA__<section>__<KEY>` variable of the container.

| Setting | How the tool sets it |
| --- | --- |
| A generated key | `[security] SECRET_KEY` |
| The install lock | `[security] INSTALL_LOCK = true` |
| Registration off | `[service] DISABLE_REGISTRATION = true` |
| Sign-in required to view | `[service] REQUIRE_SIGNIN_VIEW = true` |
| The port on 127.0.0.1 only | `-p 127.0.0.1:3900:3000` on the container |
| SSH off | `[server] DISABLE_SSH = true`, and no published port 22 |
| The egress list | `[security] EGRESS_MODE = strict` with `ALLOWED_HOST_LIST = loopback`, and the same two keys under `[migrations]` |
| Actions off | `[actions] ENABLED = false` |

The four role accounts are of type Bot. Each is the one member of a team of its own name, and the tool gives that team this access to the repository. The tool saves one token for each role account in the operator's [`gitea/` folder](#operator-files).

| Account | Access |
| --- | --- |
| `crew-board` | code read, issues write, pulls read |
| `crew-sync` | code write |
| `crew-author` | code read, issues write, pulls read |
| `crew-review-diff` | code read, issues write, pulls read |

The 13 labels of the board are the labels that [`ontofactory crew`](commands.md#crew) puts on its cards: one label `stage/<name>` for each of the 12 [stages](how-it-works.md#stages), and `needs/person`. The tool makes each `stage/` label exclusive, with the color `#1d76db`, and `needs/person` not exclusive, with the color `#d93f0b`. It makes the labels after the rule on `main` and before it reads the repository with the role tokens, and it prints `labels of the board: <a> made, <b> there`. The second command has no check of the labels. A run of `ontofactory crew` names a label that the server lacks. The card program writes its cards with the token of `crew-board`.

The admin account, `crew-admin`, has a random password that the tool never reads, so nobody knows it. Admin work on the server therefore needs `docker exec`. The tool keeps no admin token: each run makes one, holds it in memory and deletes each token of the admin account at its end, also after a failure and after Ctrl-C. A run that stops before it makes its admin token deletes none, as a `--check` run does when the container does not run, a token file is missing or `token-digests` does not give the sha256 of each token. Ctrl-C ends the run with the line `FAIL interrupted`, and Ctrl-C during those deletes ends them. When the server refuses a delete or gives no answer to it, the tool sends the other deletes, says that the admin tokens were not all deleted and ends with exit code 1. An admin token can then stay on the server until a later run gets as far as those deletes and deletes it. The same holds after a run that the system kills, and after a token command that makes a token and prints none that the tool can read. Run one copy of the tool at a time: a run that ends deletes the admin token of a run that is still at work.

The account for a person is `crew-owner`, in a team with read access. The tool writes its first password to `crew-owner.password` in the `gitea/` folder and prints the path of that file, never the password. When the tool makes the account and does not get as far as that file, for example because it cannot save it, it runs the delete command for the account, prints that command's exit code and stops. After exit code 0 the next run makes the account again with a new password. After another exit code the account can still be there, with a password that nobody has. Delete it with `docker exec -u git ontofactory-gitea gitea admin user delete --username crew-owner`, then run the tool again. Sign in as `crew-owner` at `http://127.0.0.1:3900` with the password from the file. The account must change its password at the first sign-in, so the server then asks for a new one. Delete the file after that.

A second run makes nothing that exists already. It does not change the visibility or a branch setting of a repository, the access of a team, a rule or a label that it finds, or whether an account that it finds is a Bot or an administrator. When the server does not give `is_admin` false for a role account, or the account is not of type Bot, the tool stops before it makes or deletes a token for a role, so each role token that is live stays live. It puts the repository and the member into each team that has the access that the tool gives it, also into a team that was there, and it gives a repository that it finds the rule, `main` and each of the 13 labels when they are missing. When the repository on the server is not private, the tool stops before it gives access or pushes. It stops in the same way when the default branch of the repository is not `main`, or when the default target branch of its pull requests is set to another branch. Change that setting on the server, or remove the repository there, before you run the tool again. When a team has another access than the tool gives it, the tool stops before it adds the repository or the member to that team, and before it pushes. It takes the teams in the order of the table above, with the team of `crew-owner` last, so the teams before that one have their repository and member by then. When the rule on `main` is not the tool's rule, or has a team in its merge list or in its approvals list, or a bypass list, the tool stops before it pushes. When a label with one of the 13 names is there more than once, or is there with another `exclusive` value, the tool stops before it makes a label and before it pushes. Its line is `FAIL labels of the board: <name> is there <k> times` or `FAIL labels of the board: <name> is there with another exclusive value`. The tool does not compare the color of a label, and it checks no label with another name, also one whose name starts with `stage/`. The tool sets no restart policy, so after a restart of the machine the container is stopped, and a run of the tool starts it. For a new token of a role, delete its token file and run the tool. The tool then deletes the old tokens of that account on the server and makes a new one. A run that makes a role account makes a new token for it too, and writes it over a token file that was kept from an earlier server. When a run stops after it made the role accounts and before it made their tokens, the next run takes the kept files as they are, and it then stops before the push with the names of the refused roles.

To remove the server:

```bash
docker rm -f ontofactory-gitea
docker volume rm ontofactory-gitea-data
```

Then delete the operator's `gitea/` folder. After that, a repository whose `[crew] repository` is set starts no run until you empty the key or run the tool again.

The setup and the card program have these limits:

- Gitea is outside the landing path. No stage of a run calls the server or waits for it.
- Nothing here stops code that runs on the host from reading the token files, [agent-written code](DESIGN.md#where-agent-written-code-runs) included.
- A role token has no expiry, and it reaches each repository that its account can reach.
- The client sends each request to `127.0.0.1:3900` and does not check what listens there. Each authenticated call carries the credential supplied to the client. While the server is down, another local process can listen on that port and get the token of a call. The card program sends the token that it read from `crew-board.token` with each call. With `[crew] repository` set, a shift tries to start it after each pass whose first line it wrote and printed, also while the server is down, and not while `STOP` exists.
- An answer of the server has no size limit: the client reads each answer whole.
- When the runner stops a run because an agent's output holds a role token, the token stays in the events file of that call. It is also in the call's line of the factory log when the agent's `RESULT:` line held it. Make a new token for each role before the next run.
- The first command does not test that a token file holds the token of its own role, because each role can read the repository. The second command uses each token in its role, so it fails when two token files are swapped.
- With the egress list, the server sends no webhook to the host.
- A container on a Docker network that is not internal can reach the port through `host.docker.internal`. The test and smoke containers of larkspur-erp run on such a network. They hold no token. The agent cell must not reach the port. `tools/cell_check.py` asks for the port from the cell by the name `host.docker.internal`, and the drill fails when the cell reaches it. It does not ask for the port by an address of the host.
- The client sends no call to a path that ends in `status` or that has a part `statuses`. So the tool cannot set up a repository with one of these two names.
- A `--check` run that the system kills leaves its scratch repository, `crew-check-` and eight hex characters, on the server and its clone in the temp folder. No later run removes them. When the request that makes the scratch repository gets no answer or an error status, the tool sends no delete for it, and the `not run` line of each of the nine checks on the scratch repository names it. Ctrl-C during that request can leave the repository too, and then no line of the run names it.
- The tool makes the `gitea/` folder with mode `0700` and each file that it saves there with mode `0600`. A folder that was there before the first run keeps its mode. On Windows the file mode has no effect, and each file takes the access list of the folder. A folder that the tool makes there gets an access list with entries for SYSTEM, the Administrators group and the folder's owner only (seen with Python 3.11.13, 3.12.12 and 3.13.17).
- The tool writes each file that it saves in the `gitea/` folder to a part file first and then moves it into place. The part file is a new file in that folder, and its name starts with the name of the file and ends in `.part`. A run that the system kills between the two steps leaves the part file, with a token, the first password or the digests in it. So does a run whose move fails when the system also refuses the removal of the part file, as Windows can while another program has that file open. No later run reads or removes such a file, so delete it.
- The card program, [`ontofactory crew`](commands.md#crew), and the label step of the tool are tested on fakes, and no test of the two opens a connection to a server. Where this page or [Commands](commands.md#crew) says "by the server's source", the sentence rests on a reading of the source of Gitea v28.5.0 and never ran on a server. In a test on a server on 2026-12-25, Bot accounts ran the list of the open issues, and the admin account alone ran the list with `state=all`. That test also ran a create call by the admin account, a body edit with its version, a state edit to closed, a label call with one name on an issue and the making of an exclusive label. These calls of the card program never ran on a server: a create call by a Bot account, a list with `state=all` by a Bot account, a list with rows on a second page, a title edit, a state edit to open and an edit of a closed issue. Of its label calls, the removal of a label from an issue never ran there, and neither did a call with two names or with a name that the repository lacks. Of the calls of the tool, the list of the labels of a repository and the making of a label that is not exclusive never ran there. The status 401 for an issue call or a label call with a token that the server does not know never ran there, and neither did the status 403 for such a call with a token or an account that may not do it. For each of these, the card program and the tool follow the server's source. On a server, the statuses 401 and 403 ran for other calls only: the test of 2026-12-25 got 403 for a status call, and the tool asks for 401 or 403 at `GET /version` with a deleted admin token.
- The labels whose name starts with `stage/` and the label `needs/person` are the card program's. A person who puts another `stage/` label on a card loses it at the next run: the server takes an exclusive one off when the program adds its own, and the program takes the other kind off. Each label with another name stays on the card.
- The card of an item that a person gives up stays open, with `needs/person` when its stage failed. No command of the factory ends such an item. A person who closes the card on the board sees it open again after the next run of the card program, because the program writes the state that it computes.
- One checkout of a target writes its board. A second checkout of the same target, such as a linked worktree for the shift beside a clone for runs by hand, has a run record of its own. Each run of the card program then writes the cards from the record of its checkout, and names the cards of the other record as open cards with no item.
- The board is the one that the config of the checked-out branch names when the command starts. `ontofactory shift` and `ontofactory crew` read that file when they start, and a pass can leave the clone on the branch of an item. A branch of an item that was made before the key was set does not have the key. Then the shift starts no card program, or the card program ends with exit code 2 and its text is the `crew:` line of the shift log. After a change of the name, a run from an older branch writes the board of the older name. The call lines of `crew.log` name the repository in each path.
- The card program reads the list of the cards at most once for each run, so a person can edit a card between that read and a write. A body edit carries the version that the program read. By the server's source, a body edit raises the version of a card, and a title edit, a label change and a state change do not. So when a person edits the body between that read and a body edit of the program, the server refuses the program's edit with the status 409, and the item fails for this run. When a person changes only the title, a label or the state in that time, the body edit of the program passes. A title edit, a label call and a state edit carry no version, so the program's value replaces the person's.
- While a run of the card program holds the checkout lease, `ontofactory run` and `ontofactory plan` on that checkout end with exit code 2 and the text `another writer holds the checkout lease: <folder>`. Each other command that takes that lease on the checkout ends with an error in that time too, such as `bend-approval`, and `prove` and `receipt` of a Bend item. The run of the card program holds the lease until its work on the items ends.
- A shift that is interrupted while it waits for the card program has no code that ends the card program. Unless the interrupt reaches the card program too, as the interrupt key of a POSIX terminal reaches each process of the foreground group, the card program goes on to its own end, with both leases. The shift log gets no `crew:` line for that run. No run showed either case. An error of the shift's wait that is not the limit, and an error of the kill at the limit, leave the card program in the same way. The `crew:` line is then `could not run: <error type>`, and the card program can go on to its own end, with both leases.
- The card program reads each error of the system's lock call on `shift.lease` as a taken lease, as the shift does. So a lock error that is no taken lease gives the run line `the shift lease is taken: no call` with exit code 0.
- The shift reads the end of the card program's output through the same open file that the card program wrote to. A process that the card program started, that lives on after the card program ended and that still writes to that output shares the position in the file with the shift. The `crew:` line of the shift log can then be cut or mixed with the text of that process. The line that the card program printed can also be lost. When the shift then reads no line that is not empty, the `crew:` line is `exit code <n>, no output`. On Windows, the file with that output stays in the folder for temporary files while that process holds it open.
- The shift's wait for a card program that it killed at 120 s has no time limit of its own. A card program that the system does not end at once holds the shift for that time.
- The shift does not catch an error of its print to stderr, the one for a `crew:` line that it cannot write or print. Such an error ends `ontofactory shift` as an error.
- The two texts of the card program that name the `gitea/` folder hold its path as it is, and each write of the shift to its log holds the name of the checkout folder as it is. Neither goes through the replacement of the token of `crew-board` with `***`, and the shift does not read that token. So a home folder whose path holds that token, or a checkout folder whose name holds it, puts it into those texts. The shift also replaces no token in the text that it takes from the card program's output for the `crew:` line. A card program that ends with an error of its config file can print the path of that file, as it does for a TOML syntax error, so the name of a folder above the checkout counts too. The line of the pass goes through no replacement either. It can hold text of the run record, such as the `version` value of a record that the pass cannot load.
- A call whose answer the card program did not get can still take effect on the server. A create call with no answer can make the card. The run ends at that call and does not send it again. A card that shows up after the next run made another is the second card of its item, and the run line names it while it is open.
- The card program's limit of 10 s is for each socket operation of a call. A server that sends an answer in small pieces can hold a call for longer, and with it both leases. When a card program that the shift started still runs at the end of the shift's wait of 120 s, the shift tries to kill it. A run by hand goes on until the answer ends or a person stops it, and no pass of the shift starts an item in that time.
- An issue that an admin deletes while the card program reads the pages of the list moves each later row up by one, so the run can miss a row. An item whose card it missed gets a second card. No list with rows on a second page ran on a server.
- A card that a person gives a dependency on an open issue cannot be closed. The server answers 412, and the card program counts the item as failed at each of its runs until the dependency goes. The test on a server on 2026-12-25 got this answer at the close of an issue.
- Each command of the factory that loads the runner starts one git process when it loads, with no time limit, and `ontofactory crew` is one of them. For a card program that the shift started, the shift tries to kill the program at the end of its wait of 120 s, and the git process can live on. A run by hand waits for it. At that time the run holds no lease and has read no token.
- The card program's own file reads, file writes and computing have no time limit. A run looks at its clock before each item and each call.
- A title or a body that the server stores in another form than the one that the card program sent costs one call at each run, and for a title, by the server's source, one comment. The program's rules for a title and a body cover the forms that the server's source shows: a title of more than 255 bytes, white space at the ends of a title, and a NUL in a title or a body.
- A card holds what the run record holds. The card program replaces its token with `***` in its own lines, but for the path of the `gitea/` folder and the text of an error of its config file, and not in a title or a body.
- A run by hand that a person starts with `python -m ontofactory crew` inside the target checkout has that folder first on its import path, as each command of the factory that is started so.
- The shift starts the card program with Python's `-P` option, so the program does not find the package through its working folder. A shift whose interpreter finds `ontofactory` in that way alone starts a card program that cannot load the package. The `crew:` line of the shift log then holds Python's text `No module named ontofactory`, at each pass, and no card is written. A package that is installed, or that `PYTHONPATH` names, is found.

## Commits and commands

Commit `config.toml` on the default branch before `ontofactory run`. The runner commits what each stage may change and nothing else. Commits leave out the run record and log under `factory-runs/` (`lifecycle.json`, `attempts.jsonl`, `attempts.anchored`, `events/` and the `*.gh.jsonl` call logs), `.ontofactory/ontology.json`, `.ontofactory/cache/`, `.hypothesis/` and `.pytest_cache/`. Other files under `factory-runs/` can be committed, such as Larkspur's `errorlog-baseline.json`.

Deploy, smoke, reset and test commands run without a shell. In the deploy, smoke and reset commands, `{item}` becomes the item id. On Windows a backslash stays a path separator. Put quotes around an argument that holds spaces, such as `"C:\Program Files\Git\bin\bash.exe"`. A bare `bash` does not start WSL. When PATH finds WSL's `bash.exe` first, the factory runs `bin\bash.exe` from the Git for Windows folder above the `git` on PATH, and the command fails if there is no such file. To run WSL's bash, give its full path.
