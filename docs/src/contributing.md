# Contributing

SwiftArena is developed on GitHub. Bug reports, connectors, and fixes are
welcome as issues and pull requests on
[yasho191/SwiftArena](https://github.com/yasho191/SwiftArena).

## Set up

```bash
git clone https://github.com/yasho191/SwiftArena
cd SwiftArena
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,docs]"
```

## Run the checks

CI runs these on Python 3.11 to 3.13, and a pull request merges only when all
of them pass:

```bash
ruff check
ruff format --check
mypy
pytest
mkdocs build --strict -f docs/mkdocs.yml
python scripts/check_docs.py
```

The default `pytest` run never touches the network or a GPU. Tests that need a
real service carry the `live` marker and run in the Live and Contract
workflows:

```bash
pytest -m live tests/sandboxes
```

!!! warning "Hosted-provider tests run in CI"

    The hosted-provider tests run only in GitHub Actions, with the repository's
    own secrets. Don't point them at an account you use for anything else.

## Add a connector

A backend, sandbox, or deploy target is one class that fills in its family's
hooks, plus a test module that subclasses the family's contract suite.
[Writing a connector](connectors.md) has a runnable skeleton for each family.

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
its unit, live, and performance checks. See the
[harness roadmap](harness.md#roadmap) for the format, and open an issue to
discuss an entry before you write the code.
