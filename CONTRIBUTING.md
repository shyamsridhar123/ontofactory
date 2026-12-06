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

[Getting started](docs/getting-started.md) shows what to try next. [Design](docs/DESIGN.md) explains the package layout.

## Run the tests

Run the main suite:

```bash
uv run pytest -q
```

One test, `test_three_real_erpnext_doctypes_by_path`, reads three ERPNext v16.61.0 doctypes. ERPNext is not in this repository. The test reads it from the folder in `ONTOFACTORY_ERPNEXT_SRC`, or from `.ontofactory/upstream/erpnext` in a larkspur-erp checkout next to this one. Without either, the test fails. For the variable, give the inner `erpnext` folder of an ERPNext v16.61.0 checkout.

The `semantica` extra has its own tests:

```bash
uv sync --extra semantica
uv run pytest -q tests_extras
```

For each pull request, CI runs the main suite on Ubuntu, and the extra tests on Ubuntu and Windows.

## Open a pull request

1. Fork the repository, and make a branch from `main`.
2. Keep each pull request to one change.
3. Add or change the tests that show that the change works.
4. Update the docs page that describes the behavior. The [docs index](docs/README.md) lists the pages.
5. In the pull request description, say what changed and how you tested it.

## Keep identifiers out of the repository

The repository is public. Do not commit tenant IDs, subscription IDs, resource names, home folder paths, email addresses, keys or tokens. This applies to code, tests, docs, fixtures and logs. Use a placeholder instead.

## Vendored code

`src/ontofactory/ontology/autoontology/` holds two files from NVIDIA Auto Ontology, under the Apache License 2.0. Keep them as they are upstream. The [notice](README.md#notice) in the README gives the details.

## License

When you contribute, you agree that your contribution is under the [MIT License](LICENSE) of this repository.
