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
    pip install -e ".[dev]"
    ```

    Use this to work on SwiftArena itself. [Contributing](../contributing.md)
    lists the checks that CI runs.

Check that it imports:

```bash
python -c "import swiftarena; print(swiftarena.__version__)"
```

## Optional extras

The core install covers labeling with any model that LiteLLM reaches and the
Docker sandbox. Extras add the SDKs that other connectors need.

| Extra | Adds | Needed for |
|---|---|---|
| `aws` | boto3 | `FargateSandbox` |
| `modal` | the Modal SDK | `ModalSandbox` |
| `serving` | GuideLLM, PyYAML | `ComposeTarget` deploys and their benchmark gate |
| `docs` | MkDocs Material, mkdocstrings | building this site |
| `dev` | ruff, mypy, pytest, boto3, type stubs | running the test suite |

Install one or more with the usual bracket syntax:

```bash
pip install "swiftarena[serving,modal] @ git+https://github.com/yasho191/SwiftArena"
```

## Outside tools

Some connectors drive a tool that pip doesn't install:

| Tool | Used by |
|---|---|
| [Ollama](https://ollama.com) | `ollama_chat/` model strings and Ollama entries, for local models on a CPU or a Mac |
| [Docker](https://docs.docker.com/engine/install/) with Compose | `DockerSandbox` and `ComposeTarget` |
| A GPU host with the NVIDIA Container Toolkit | `ComposeTarget` with vLLM |

Nothing in the default test suite needs any of them. The tests run offline
against scripted fakes.

## Next steps

- [Quickstart](quickstart.md): score two responses offline, then with a local model.
- [Model providers](../guides/providers.md): connect a hosted or self-hosted model.
