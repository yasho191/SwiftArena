# Contributing

SwiftArena is developed on GitHub. Bug reports, connectors, and fixes are
welcome as issues and pull requests on
[yasho191/SwiftArena](https://github.com/yasho191/SwiftArena).

## Set up

```bash
git clone https://github.com/yasho191/SwiftArena
cd SwiftArena
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,docs,harness]"
```

## Run the checks

CI runs these on Python 3.11 to 3.13, and a pull request merges only when all
of them pass:

```bash
ruff check
ruff format --check
mypy
lint-imports
python scripts/check_code_rules.py
pytest
mkdocs build --strict -f docs/mkdocs.yml
python scripts/check_docs.py
```

`lint-imports` and `scripts/check_code_rules.py` hold the code rules in
[Design](design.md): imports point down the layers, and each package defines
its models in its `records.py`. A new top-level package needs a layer in
`[tool.importlinter]` in `pyproject.toml` before the checks pass.

The default `pytest` run never touches the network or a GPU. The tests of the AWS
clients and the S3 store against AWS Emulator need Docker, and build its pinned image on first
use; CI runs them in their own job:

```bash
pytest -m emulator
```

The platform's end-to-end tests run on a real EKS cluster, in an AWS account you
choose, from `scripts/e2e/` (H.9). The account, the profile, the region, and the
cluster come from your environment, never from a file in the repository.

## Add a connector

A connector is one class that fills in its family's hooks, plus a test module
that subclasses the family's contract suite in `tests/contracts/`.
[Adding an integration](design.md#adding-an-integration) lists the steps.

## Keep the docs in sync

A pull request that changes public behavior updates the docs in the same pull
request. CI fails it otherwise:

- Every ```` ```python ```` block in `docs/src/` and `README.md` runs under
  pytest, offline, in page order. Fence interface sketches as ```` ```pyi ````
  so they don't run.
- `scripts/check_docs.py` fails when `design.md` names something the code
  doesn't have, unless the name is marked planned with a harness roadmap
  step, such as "(H.1)".
- The API reference is generated from docstrings, and every public name must
  appear on a reference page.

[Design](design.md#docs-stay-in-sync) lists every check, and
[Quality bar](design.md#quality-bar) covers code style.

## Plan before you build

Larger changes start as a roadmap entry: the files, the change, the result, and
its unit, end-to-end, and performance checks. See the
[harness roadmap](harness.md#roadmap) for the format, and open an issue to
discuss an entry before you write the code.
