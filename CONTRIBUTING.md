# Contributing to ontofactory

ontofactory is experimental, so its commands, files and settings can change in any version. Issues and pull requests are welcome. For a large change, open an issue first, so that we can agree on the approach before you write code.

## Set up a development copy

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

1. Clone the repository:

   ```bash
   git clone https://github.com/shyamsridhar123/ontofactory.git
   cd ontofactory
   ```

2. Install the package and the development tools:

   ```bash
   uv sync
   ```

3. Make sure that the command runs:

   ```bash
   uv run ontofactory --help
   ```

[Getting started](docs/getting-started.md) shows what to try next. [Design](docs/DESIGN.md) explains the package layout. The factory remains Python; `uv sync` does not install the Bend toolchain or container images. For native integration checks, provision the pinned images and build inputs described below. No host Bend installation or GPU is needed.

## Run the tests

Run the main suite, including the fast Bend protocol and lifecycle tests:

```bash
uv run pytest -q
```

One test, `test_three_real_erpnext_doctypes_by_path`, reads three ERPNext v16.61.0 doctypes. ERPNext is not in this repository. The test reads it from the folder in `ONTOFACTORY_ERPNEXT_SRC`, or from `.ontofactory/upstream/erpnext` in a larkspur-erp checkout next to this one. Without either, the test fails. For the variable, give the inner `erpnext` folder of an ERPNext v16.61.0 checkout.

The `semantica` extra has its own tests:

```bash
uv sync --extra semantica
uv run pytest -q tests_extras
```

### Bend integration and acceptance

The main suite does not run `tests_bend/`. Changes to native verification, the compiler binding, application gates or release controls also need real Linux/amd64 container checks. Use a trusted factory checkout and Docker in Linux-container mode on Windows. Do not run unreviewed checkout scripts against your Docker engine or operator state.

Follow [the Bend test guide](tests_bend/README.md) to acquire the pinned inputs and run the factory regression:

```sh
# Online preparation on a fresh runner; refuses to overwrite an existing cache.
python3 -I -B tools/bend_ci.py acquire
# Build from those inputs and check the reference component offline.
python3 -I -B tools/bend_ci.py verify
```

On Windows, replace `python3` with `.\.venv\Scripts\python.exe`. If the cache is already provisioned, run only `verify`. This checks the real kernel, a rejected threshold mutation and six compiled-interface cases. It is not the full application/release suite or a target repository's release approval.

For broader Bend changes and every toolchain upgrade or rollback, use a clean, trusted factory revision and rerun [the full local acceptance campaign](docs/evaluations/bend-campaign-protocol.md):

```sh
python3 -I -B tools/bend_evaluate.py --output-dir NEW_DIR
```

Provision the exact reviewed compiler and Python test images first. `NEW_DIR` must not exist; its parent must exist outside every Git checkout and operator state. Use the factory environment's Python, and supply `--extras-python /absolute/path/to/python` if the pinned RDF extra is in a separate environment. [Getting started](docs/getting-started.md#try-bend-in-a-dedicated-sandbox) lists the prerequisites. Retain failure diagnostics and raw evidence privately, and report which checks actually ran. A skipped or unavailable native checker is not a pass.

### What CI covers

| Job | Coverage |
| --- | --- |
| `test` | Main Python suite and CLI help on Ubuntu, with the ERPNext fixture fetched for the run |
| `semantica-extras` | Optional RDF tests on Ubuntu and Windows |
| `bend-regression` | Pinned input acquisition, offline image build, native proof rejection control and compiled discount cases on Ubuntu 24.04 |

The factory CI job is regression evidence, not the protected `ontofactory-bend-ci` check on an enrolled target's actual PR head. Local scripted authorship, GitHub reviews and delivery do not establish live model use, human approval or a hosted release. Keep those claims separate in test reports.

## Preserve the Bend trust boundaries

- Keep enrollment, law approval, the evidence ledger and release policy outside candidate-controlled files. A manifest describes obligations; it cannot approve itself.
- Keep approved laws and frozen checks unchanged during implementation and proof repair. A changed specification needs a new human approval, not a weaker proof target.
- Check the named implementation, not a parallel model. Keep negative controls for missing tools, unfinished proofs, changed source, broken Python callers and stale or substituted evidence.
- Preserve the distinction between `bend-proved` and `runtime-tested`. Compilation, the Python adapter and deployment are outside the source theorem.
- Keep the factory regression build separate from the reviewed release image. Do not change a release pin merely to accept a rebuilt image.
- Do not replace current human review, App identity, the operator's [branch policy](docs/bend-release.md#branch-policy), exact-artifact checks or smoke recovery with a green local test or copied receipt.

Read [the manifest contract](docs/bend-manifest.md), [release runbook](docs/bend-release.md) and [local acceptance report](docs/evaluations/2026-12-08-bend-pdd-local-acceptance.md) before changing these controls. A live pilot needs separate authorization for the repository, model budget, human reviewer and disposable destination.

## Open a pull request

1. Fork the repository, and make a branch from `main`.
2. Keep each pull request to one change.
3. Add or change the tests that show that the change works.
4. Update the docs page that describes the behavior. The [docs index](docs/README.md) lists the pages. Update [Attribution](ATTRIBUTION.md) when upstream sources or toolchain pins change.
5. In the pull request description, say what changed, how you tested it and what you did not test. For Bend, distinguish fast tests, real container checks, the acceptance campaign and any separately authorized live evidence.

## Keep identifiers out of the repository

The repository is public. Do not commit tenant IDs, subscription IDs, resource names, home folder paths, email addresses, keys or tokens. This applies to code, tests, docs, fixtures and logs. Use a placeholder instead.

## Upstream code and attribution

`src/ontofactory/ontology/autoontology/` holds two files from NVIDIA Auto Ontology, under the Apache License 2.0. Keep them as they are upstream. The [notice](README.md#notice) in the README gives the details.

Bend is fetched at the commit pinned in `tools/bend_image.py`, not vendored into the Python package. Keep its license and the Lean release notices in the verifier image. Record the source of adapted proofs, including the natural-number fixture's Bend guide example. Preserve the separate licenses of build tools and their bundled components; [Attribution](ATTRIBUTION.md) links the pinned upstream notices.

## License

When you contribute original code, you agree that your contribution is under the [MIT License](LICENSE) of this repository. Third-party material retains its upstream license and notices.
