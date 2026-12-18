# Installation

SwiftArena needs Python 3.11 or later. It isn't on PyPI yet, so install it from
the GitHub repository.

## Install the package

=== "pip"

    ```bash
    pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
    ```

=== "uv"

    ```bash
    uv pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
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

## Optional extras

The core install covers the Docker sandbox, component specs, and the deploy
target template. Extras add what the other connectors and the tooling need.

| Extra | Adds | Needed for |
|---|---|---|
| `harness` | FastAPI, Uvicorn, boto3, PyYAML | the API, the AWS clients and the S3 store, and `load_campaign`, which reads `campaign.yaml` |
| `serving` | [AIPerf](https://github.com/ai-dynamo/aiperf), PyYAML | `ComposeTarget` deploys and their benchmark gate |
| `docs` | MkDocs Material, mkdocstrings | building this site |
| `dev` | ruff, mypy, import-linter, pytest, type stubs | running the checks; the test suite needs `harness` too |

Install one or more with the usual bracket syntax:

```bash
pip install "swiftarena[serving] @ git+https://github.com/yasho191/SwiftArena"
```

## Outside tools

Some connectors drive a tool that pip doesn't install:

| Tool | Used by |
|---|---|
| [Docker](https://docs.docker.com/engine/install/) with Compose | `DockerSandbox` and `ComposeTarget` |
| A GPU host with the NVIDIA Container Toolkit | `ComposeTarget` with vLLM |

Nothing in the default test suite needs any of them. The tests run offline
against scripted fakes.

## Next steps

- [Quickstart](quickstart.md): run a check in a sandbox, offline and then on Docker.
- [Serving open models](../guides/serving.md): deploy vLLM or Ollama behind three gates.
