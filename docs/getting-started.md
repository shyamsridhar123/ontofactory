# Getting started

Start with the local router. For proof-driven development, choose the [Bend pilot](#try-bend-in-a-dedicated-sandbox) or the existing [Python sandbox](#check-a-proof-lane-spec). Neither is required to try routing.

## Install

ontofactory needs Python 3.11 or later and [uv](https://docs.astral.sh/uv/). The runtime uses only the standard library.

1. Clone the repository.

   ```bash
   git clone https://github.com/shyamsridhar123/ontofactory.git
   cd ontofactory
   ```

2. Select the reviewed factory revision you intend to run, then install ontofactory and its test tools.

   ```bash
   uv sync
   ```

3. Check the installed command from this trusted factory checkout. For an enrolled pilot, the command list must include `bend-approval`; do not use a Python-only installation instead.

   ```bash
   uv run ontofactory --help
   ```

`uv sync` installs the Python factory, not the Bend toolchain. Run `uv run ontofactory` here, or use this environment's installed command (`.venv/Scripts/ontofactory.exe` on Windows, `.venv/bin/ontofactory` on Linux). Pass the application checkout as `--repo TARGET`; do not install or run the candidate's copy of the verifier. Keep the factory checkout clean for `plan` and `run`, which record its Git revision.

## Try it with no service

With `--backend local` or `--backend rule`, `route` needs no configuration file and no network. Backend `local` is a small model that reads the issue text. Backend `rule` is the keyword rule alone.

1. Route an issue text with the local model.

   ```bash
   uv run ontofactory route --backend local "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
   ```

   The first line gives the lane and the part of the lane policy that set it: `lane proof (set by keyword)`.

2. Route a text with the keyword rule alone.

   ```bash
   uv run ontofactory route --backend rule "Fix the typo on the delivery note print format"
   ```

   The text has no money or access words, so the lane is test.

3. Run the tests.

   ```bash
   uv run pytest -q
   ```

   In CI on Linux the suite takes about a minute. On the Windows machine used to write this guide, it took 31 minutes.

## Build the ontology of a Django app

The Django adapter reads a Django project's source with Python's `ast` module. You do not install Django or the project's dependencies.

1. Add `.ontofactory/config.toml` to the project. `code_paths` and `graph_paths` name the folder that holds the Django apps.

   ```toml
   [ontology]
   adapters = ["django"]
   code_paths = ["src"]
   graph_paths = ["src"]
   framework_packages = ["djmoney"]
   ```

2. Build the ontology, then count what it holds.

   ```bash
   uv run ontofactory ontology build --repo ../my-django-app
   uv run ontofactory ontology stats --repo ../my-django-app
   ```

   Each concrete model is an entity such as `Entity:order.SalesOrder`. [Configuration](configuration.md#adapters) gives the keys for role maps and transition decorators, and the config that reads InvenTree.

## Optional tools

The factory finds optional tools through `[tools]` in the config, then this checkout's `.tools/` folder, then PATH. A missing tool is reported as unavailable. The `verify` extra adds hypothesis. The `semantica` extra adds Semantica, pySHACL, rdflib and owlrl, about 400 MB. To install it, run `uv sync --extra semantica`.

| Tool | Used for | Default location |
| --- | --- | --- |
| graphify 0.9.91 or later | The code graph (`index`, `ontology build`); Python's `ast` module when graphify is missing | `.tools/graphify/Scripts/graphify.exe` (`bin/graphify` off Windows) |
| CrossHair | `prove --method symbolic` | `.tools/verify/Scripts/crosshair.exe` (`bin/crosshair` off Windows) |
| hypothesis | Property checks on domains too large to enumerate | the `verify` extra |
| Semantica 0.7.0, pySHACL, rdflib, owlrl | `ontology shacl`, and `ontology export --format ttl` or `jsonld` | the `semantica` extra |
| Claude Code 2.1.295 | The agents. The engine runs only the build whose sha256 `engine/claude.py` pins. | `[engine] command` |
| `az`, `gh` | Sign-in for the engine and Decision-1.1; issues, pull requests and commit statuses | PATH, signed in |

graphify reads a temporary copy of the sources and writes only under `.ontofactory/cache/`. It runs with `GRAPHIFY_NO_AUTO_REFRESH=1`, so it never rewrites your global graphify skill files.

## Try Bend in a dedicated sandbox

1. Start with [the discount example](../examples/bend_discount/). Compare its [laws](../examples/bend_discount/specs/SALE/LAWS.bend) with the [proof](../examples/bend_discount/proofs/SALE/PROOF.bend) about `app/policy.bend`. The Python bridge calls the compiled executable. These fixtures are not a human approval. Use Docker with Linux/amd64 support (Linux-container mode on Windows); no GPU or host Bend installation is needed.
2. Provision the [pinned CPU checker/compiler image](../src/ontofactory/pdd/bend_build.py) and [Python test image](../src/ontofactory/pdd/bend_app_tests.py) locally. Follow the [build instructions](../tests_bend/README.md) for factory regression or [transfer the exact images](bend-release.md#before-enabling-a-sandbox) for a target gate. From the trusted factory root, test the compiler image as follows, replacing `COMPILER_IMAGE_ID` with the full reviewed `sha256:` ID:

   ```sh
   python -I -B tools/bend_image.py verify COMPILER_IMAGE_ID
   ```

   A fresh regression build can have a different image ID. Do not substitute a tag or change the release pin to accept it.
3. From a clean factory revision containing the campaign driver, use the factory environment's Python. The [local acceptance protocol](evaluations/bend-campaign-protocol.md) compares discount, Boolean access and natural-number workloads and specifies which negative controls must fail. Give each run a new output directory:

   ```sh
   python -I -B tools/bend_evaluate.py --output-dir NEW_DIR
   ```

   `NEW_DIR` must not exist. Its parent must already exist and be outside every Git checkout. For example, use `../ontofactory-acceptance-001` if the factory's parent is not in another checkout, or choose a new directory under an operator-private temp folder.

   The RDF regressions use the current interpreter by default. If it lacks the pinned RDF extra, append `--extras-python /absolute/path/to/python`, pointing to an interpreter with that extra installed. Keep the results and raw diagnostics, including failures. They are not release authorization; scripted model use or review does not establish live acceptance.
4. Only with separate permission for a real sandbox and model budget, [enroll one item](configuration.md#bend-enrollment-and-backout) and provision the isolated agent cell. From the factory installation, use `ontofactory plan ITEM --issue NUMBER --repo TARGET`. A person answers the cards, reviews both digests and records [law approval](commands.md#bend-approval). Then `ontofactory run ITEM --repo TARGET` resumes authoring and verification. Without an operator release policy it waits at PR. A real App, eligible human reviewer and disposable destination are [separate release prerequisites](bend-release.md). GitHub protection is the default, but optional for a [pinned private pilot branch](bend-release.md#branch-policy).

## Build the two maps on the Larkspur sandbox

[larkspur-erp](https://github.com/shyamsridhar123/larkspur-erp) is an ERPNext v16.61.0 sandbox for Larkspur Field Supply Co., a fictitious firm. Its `.ontofactory/config.toml` holds the factory's settings. These steps need Docker and Bash (Git Bash on Windows).

1. Clone the sandbox next to ontofactory, from the folder that holds `ontofactory/`.

   ```bash
   git clone https://github.com/shyamsridhar123/larkspur-erp.git
   ```

2. Copy ERPNext's and Frappe's DocType metadata from the pinned image into `larkspur-erp/.ontofactory/upstream/`. The ontology reads it there, and git ignores the folder. `MSYS_NO_PATHCONV=1` stops Git Bash from rewriting the image paths.

   ```bash
   cd larkspur-erp
   mkdir -p .ontofactory/upstream
   docker create --name erpnext-src frappe/erpnext:v16.61.0
   MSYS_NO_PATHCONV=1 docker cp erpnext-src:/home/frappe/frappe-bench/apps/erpnext/erpnext .ontofactory/upstream/erpnext
   MSYS_NO_PATHCONV=1 docker cp erpnext-src:/home/frappe/frappe-bench/apps/frappe/frappe/core .ontofactory/upstream/frappe-core
   docker rm erpnext-src
   cd ../ontofactory
   ```

   Route lines record the snapshot's digest. Do not change the snapshot after items have run.

3. Build the code graph of the `larkspur` app.

   ```bash
   uv run ontofactory index --repo ../larkspur-erp
   ```

   Without graphify, `index` uses Python's `ast` module and prints a note that says so.

4. Build the ontology.

   ```bash
   uv run ontofactory ontology build --repo ../larkspur-erp
   ```

   It prints a JSON report with node counts by class and edge counts by relation. It saves `.ontofactory/ontology.json` in the sandbox.

5. Print the brief that an agent gets for an issue text.

   ```bash
   uv run ontofactory brief --repo ../larkspur-erp "Sales orders with big discounts need a manager to approve them"
   ```

   Its sections name DocTypes, fields, roles, handlers, contracts, tests and requirements. It stays within 400 tokens.

6. Route a text with the sandbox's settings. Larkspur selects Decision-1.1, so without its endpoint, add `--backend local`.

   ```bash
   uv run ontofactory route --repo ../larkspur-erp --backend local "Approval before big discounts go out on Sales Orders" --body "Above 10% needs a Sales Manager"
   ```

## Check a proof-lane spec

LFS-1, a discount approval rule, went through the proof lane. Its spec is `specs/LFS-1/contracts.py` in the sandbox. This step is optional and slow.

1. Prove LFS-1's spec against the code. `--no-trusted-run` lists the trusted-boundary tests without running them, because they need the sandbox site.

   ```bash
   uv run ontofactory prove LFS-1 --repo ../larkspur-erp --no-trusted-run
   ```

   On the Windows machine used to write this guide, it took 23 minutes. At larkspur-erp ad5c817 it ended with this line:

   ```text
   LFS-1: clauses 20 proved, 0 checked, 9 trusted, 0 uncovered; requirements 0 proved, 0 checked, 13 trusted, 0 uncovered, 0 refuted; mutation score 1.00
   ```

   A requirement takes the weakest label among the clauses and trusted entries it names. Each of LFS-1's 13 requirements names a trusted entry, so none is proved. [How it works](how-it-works.md#evidence-labels) explains the labels.

## Run the whole factory

A full run needs the sandbox site, the pinned Claude Code build, a Decision-1.1 deployment, and sign-in to Azure and GitHub. Claude Code runs on your machine and uses Claude models deployed in Microsoft Foundry.

1. Start the sandbox. The first run builds the image, creates the site and sets up the firm.

   ```bash
   cd ../larkspur-erp
   bash sandbox/up.sh
   cd ../ontofactory
   ```

2. Put the pinned Claude Code build at `ontofactory/.tools/claude/2.1.295/claude.exe`. The engine runs no other build.
3. Run the factory from `ontofactory/`, as the commands below do. `uv run` uses the project of the folder it runs in, and larkspur-erp has a project of its own. From `ontofactory/`, Larkspur's engine path `../ontofactory/.tools/claude/2.1.295/claude.exe` finds the build from step 2.
4. Sign in with `az login` and `gh auth login`.
5. Set the environment variables for the engine and for Decision-1.1. [Configuration](configuration.md#environment-variables) lists them.

   | Variable | Value |
   | --- | --- |
   | `ANTHROPIC_FOUNDRY_RESOURCE` | The bare name of the Foundry resource |
   | `ONTOFACTORY_ENGINE_TENANT` | The tenant that az's default account must be in |
   | `ONTOFACTORY_DECISION_ENDPOINT` | The https endpoint of the Decision-1.1 deployment |
   | `ONTOFACTORY_DECISION_DEPLOYMENT` | The name of that deployment |

6. For a writable walkthrough, check that both `origin` and `[project] github` name your authorized sandbox copy. Open the issue there, not in the upstream author's repository. In the example command, `../larkspur-erp` is the path to your copy.
7. Run the factory on it. The run stops when a stage waits for a person, and its `next:` line says why.

   ```bash
   uv run ontofactory run <item-id> --issue <issue-number> --repo ../larkspur-erp
   ```

8. In the proof lane, answer the decision cards. On branch `factory/<item-id>` in the sandbox, fill in each `Answer:` and `Approved by:` line in `specs/<item-id>/decision-cards.md`. In Larkspur, an `Approved by:` line must start with `sandbox-operator`.
9. Run the same command again. Decide commits the answered cards and freezes the spec.

This Larkspur Python walkthrough uses a simulated approver. The approve stage records `sandbox-operator (simulated Larkspur approver)` and says so on the pull request. That setting cannot approve Bend laws or a Bend release.

[Commands](commands.md#shift) describes one scheduled pass and the script that registers it. [Architecture in plain words](architecture.md#guards-for-runs-with-no-person) lists the guards for runs with no person.
