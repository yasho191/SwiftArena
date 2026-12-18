# Installation

SwiftArena needs Python 3.11 or later. It isn't on PyPI yet, so install it from
the GitHub repository.

## Install the package

=== "pip"

    ```bash
    pip install "swiftarena[harness] @ git+https://github.com/yasho191/SwiftArena"
    ```

=== "uv"

    ```bash
    uv pip install "swiftarena[harness] @ git+https://github.com/yasho191/SwiftArena"
    ```

=== "From source"

    ```bash
    git clone https://github.com/yasho191/SwiftArena
    cd SwiftArena
    pip install -e ".[dev,harness]"
    ```

    Use this to work on SwiftArena itself. [Contributing](../contributing.md)
    lists the checks that CI runs.

Check that it imports:

```bash
python -c "import swiftarena; print(swiftarena.__version__)"
```

## Extras

The core install holds the records, the error tree, and component specs. The
extras add the rest:

| Extra | Adds | Needed for |
|---|---|---|
| `harness` | FastAPI, Uvicorn, boto3, PyYAML | the API, the AWS clients and the S3 store, and `load_campaign`, which reads `campaign.yaml` |
| `docs` | MkDocs Material, mkdocstrings | building this site |
| `dev` | ruff, mypy, import-linter, pytest, httpx2, type stubs | running the checks; the tests need `harness` too |

The platform runs on Amazon EKS. Nothing in the default test suite needs a
cluster, a GPU, or the network.

## Next steps

- [Quickstart](quickstart.md): write a campaign and load it.
