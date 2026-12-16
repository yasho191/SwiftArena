# Serving open models

`ComposeTarget` serves an open model with vLLM or Ollama in Docker Compose on
your own machine. A deploy passes three gates before it returns an `Endpoint`,
which any OpenAI-compatible client can call. This page covers describing the
model, setting its key, deploying, the gates, calling the model, and teardown.

## Before you start

- Install the `serving` extra. It adds [AIPerf](https://github.com/ai-dynamo/aiperf),
  which runs the bench gate, and PyYAML. AIPerf brings transformers, datasets,
  and pandas with it, so the install is large.

    ```bash
    pip install "swiftarena[serving] @ git+https://github.com/yasho191/SwiftArena"
    ```

- Install Docker with Compose v2. On Linux, use Docker Engine 28.0 or later:
  earlier versions let another host on the same network reach a port published
  on `127.0.0.1`.
- A vLLM entry needs an NVIDIA GPU and the NVIDIA Container Toolkit. An Ollama
  entry runs on a CPU or a Mac.

## Describe the model

Every model SwiftArena serves is an entry in `infra/models.yaml`. The key is the
entry's name, and it names what the target creates, such as the Compose project
`swiftarena-qwen-05b`:

```yaml
--8<-- "infra/models.yaml"
```

`ModelEntry` is the schema, and [Inference infra](../design.md#inference-infra)
describes each field. It refuses an entry that its engine can't serve: a vLLM
entry without a `gpu`, or an Ollama entry whose model has no tag, or that sets
`quantization`, sets `tensor_parallel` above 1, or has no `tokenizer`. An
unknown field is refused too.

`load_models` reads a file in this format into entries by name. Add your
entries to `infra/models.yaml` in a checkout, or keep them in a file of your
own:

```python
from pathlib import Path

from swiftarena import load_models

Path("models.yaml").write_text(
    """\
qwen-05b:
  model: qwen2.5:0.5b
  engine: ollama
  context: 4096
  tokenizer: Qwen/Qwen2.5-0.5B-Instruct
  baseline_tokens_per_s: 31.7
""",
    encoding="utf-8",
)
entry = load_models("models.yaml")["qwen-05b"]
print(entry)
```

```text
name='qwen-05b' model='qwen2.5:0.5b' engine='ollama' gpu=None tensor_parallel=1 context=4096 quantization=None tokenizer='Qwen/Qwen2.5-0.5B-Instruct' baseline_tokens_per_s=31.7
```

A bad entry raises `ValueError` with the file, the entry, and the reason, such
as `models.yaml: qwen-7b: ... vllm serves on a GPU; set gpu`.

## See what will run

`render` returns the files that a deploy applies, without running anything:

```python
from swiftarena import ComposeTarget

target = ComposeTarget()
print(target.render(entry)["compose.yaml"])
```

=== "Ollama (`qwen-05b`)"

    ```yaml
    --8<-- "tests/serving/golden/compose/qwen-05b/compose.yaml"
    ```

=== "vLLM (`qwen-7b`)"

    ```yaml
    --8<-- "tests/serving/golden/compose/qwen-7b/compose.yaml"
    ```

- The port is published on `127.0.0.1` only. `ComposeTarget(port=11500)`
  changes the host port, for example when a local Ollama already uses 11434,
  and keeps the loopback address.
- Each engine image is pinned by tag and digest.
- vLLM's key is a reference, `${VLLM_API_KEY:?set in .env}`. Compose fills it
  in from the environment or `.env`, and refuses to start without it. The
  rendered file never holds the key.
- A `gpu` entry reserves `tensor_parallel` NVIDIA GPUs.

The rendered files for every entry in `infra/models.yaml` are golden files in
`tests/serving/golden/compose/`, so a change to them shows up as a reviewed
diff.

## Set the engine key

A vLLM entry needs `VLLM_API_KEY`. Ollama has no key auth, so an Ollama entry
needs no key. `infra/.env.example` names the keys, with no values:

```bash
--8<-- "infra/.env.example"
```

In a checkout, copy it to `.env`, which git ignores, and set `VLLM_API_KEY` to
a long random value, such as the output of `openssl rand -hex 32`. Compose reads
`.env` from the directory you deploy from, but the gates, the bench, and your
client read the key from the environment only, so export it too:

```bash
cp infra/.env.example .env
set -a; . ./.env; set +a
```

!!! warning "Ollama answers anyone on the host"

    With no key auth, any process on the machine can call Ollama on
    `127.0.0.1`. On a machine that other people log in to, serve a vLLM entry.

## Deploy

`deploy` serves the entry, passes the gates, and returns an `Endpoint`: the
model id the engine serves, its base URL, and the name of the key's environment
variable:

```pyi
import asyncio

from swiftarena import ComposeTarget, load_models

entry = load_models("infra/models.yaml")["qwen-05b"]
endpoint = asyncio.run(ComposeTarget().deploy(entry))
print(endpoint)
```

```text
Endpoint(model='qwen2.5:0.5b', api_base='http://127.0.0.1:11434/v1', api_key_env=None)
```

`deploy` runs `docker compose up --detach --wait`, which waits for the engine's
healthcheck, and an Ollama entry then pulls its tag. It reads the published
address back with `docker compose port`, waits up to `ready_timeout` seconds,
1800 by default, for the endpoint to list the model, and runs the gates below.
The first deploy downloads the image and the weights, so it can take a while.
Deploying an entry that is already running converges on it and returns the same
endpoint.

`model` is the id that the engine lists at its OpenAI-compatible `/v1`
routes, the routes that the gates and the bench call. The `qwen-7b` deploy
returns
`Endpoint(model='Qwen/Qwen2.5-7B-Instruct', api_base='http://127.0.0.1:8000/v1', api_key_env='VLLM_API_KEY')`.

`ScriptedTarget`, from `swiftarena.testing.serving`, runs the same `deploy`
template and gates against an in-memory engine, with a scripted bench. The
rest of this page's examples use it, so they run without Docker.
`api_key_env=None` makes it keyless, like Ollama:

```python
import asyncio

from swiftarena.testing.serving import ScriptedTarget

scripted = ScriptedTarget(api_key_env=None)
endpoint = asyncio.run(scripted.deploy(entry))
print(endpoint)
```

```text
Endpoint(model='qwen2.5:0.5b', api_base='http://127.0.0.1:8000/v1', api_key_env=None)
```

## Pass the deploy gates

Once the endpoint lists the model, `deploy` runs three gates in order:

1. **An anonymous request is refused.** When the endpoint names a key variable,
   an unkeyed `GET /models` and an unkeyed `POST /chat/completions` must both
   get a 401 or a 403. An engine without key auth, such as Ollama, passes only
   when the endpoint's host is a loopback IP address. `localhost` fails,
   because a hosts file can point it anywhere.
2. **A keyed structured call works.** One keyed `POST /chat/completions` asks
   for a reply that fits a small JSON schema, and must get one that reports its
   output tokens. A dropped connection, a 429, or a 5xx is retried.
3. **The benchmark meets the baseline.** AIPerf runs a fixed workload against
   the endpoint. The gate fails below 80% of the entry's
   `baseline_tokens_per_s`, or when any request fails.
   [Inference infra](../design.md#inference-infra) describes the workload.

Any failure tears the deploy down before the error reaches you. A failed gate
raises `GateError`, whose `gate` is `"anonymous"`, `"contract"`, or `"bench"`.
Other failures, such as a Compose error or a readiness timeout, raise
`DeployError`, which `GateError` subclasses. Here the scripted endpoint serves
20 output tokens a second against the entry's baseline of 31.7:

```python
from swiftarena import GateError

slow = ScriptedTarget(api_key_env=None, tokens_per_s=20.0)
try:
    asyncio.run(slow.deploy(entry))
except GateError as error:
    print(error.gate)
    print(error)
print(slow.engine.served)
```

```text
bench
bench gate: 20.0 output tokens/s is below 25.4, 80% of the 31.7 baseline
set()
```

The engine serves nothing afterwards, because the failed deploy was torn down.

## Record a baseline for a new entry

A new entry has no `baseline_tokens_per_s`. Its deploy passes the bench gate,
and logs the measured rate as a warning on the `swiftarena` logger. This
scripted deploy logs:

```python
from swiftarena import ModelEntry

qwen_15b = ModelEntry(
    name="qwen-15b",
    model="qwen2.5:1.5b",
    engine="ollama",
    context=4096,
    tokenizer="Qwen/Qwen2.5-1.5B-Instruct",
)
asyncio.run(ScriptedTarget(api_key_env=None, tokens_per_s=18.4).deploy(qwen_15b))
```

```text
qwen-15b has no baseline: it served 18.4 output tokens/s (TTFT 0 ms, ITL 0.0 ms); record baseline_tokens_per_s: 18.4 in its models.yaml entry
```

Record the rate in the entry, in the pull request that adds it, and every later
deploy enforces it. A baseline is a measurement on named hardware: a GPU entry's
on its `gpu`, and a CPU entry's on GitHub's `ubuntu-latest` runner. On a slower
machine, the bench gate can fail. For your own hardware, keep entries with your
own baselines in your own file.

## Call the model

The engine serves OpenAI's chat completions API at `endpoint.api_base`, so any
OpenAI-compatible client can call it. Send `endpoint.model` as the model, and
the key from `endpoint.api_key_env` as a bearer token. `key_headers`, from
`swiftarena.serving`, builds that header, and returns no header for a keyless
engine:

```python
from swiftarena.serving import key_headers


async def ask(question: str) -> str:
    response = await scripted.http_client.post(
        f"{endpoint.api_base}/chat/completions",
        headers=key_headers(endpoint),
        json={"model": endpoint.model, "messages": [{"role": "user", "content": question}]},
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


print(asyncio.run(ask("What is 2 + 2?")))
```

```text
{"answer": 4}
```

`scripted.http_client` routes the request to the scripted engine. Against a
real deploy, use a client of your own, such as `httpx2.AsyncClient()`. On a
vLLM deploy, `key_headers` reads the key from `VLLM_API_KEY` when you call it.

## Reach the model from another machine

The engine listens on `127.0.0.1` of the machine that runs it. To call a vLLM
deploy on port 8000 from your laptop, forward a local port over SSH:

```bash
ssh -N -L 8000:127.0.0.1:8000 gpu-host
```

On your laptop, call the endpoint that the deploy returned, at
`http://127.0.0.1:8000/v1`, with the same `VLLM_API_KEY` exported.

!!! warning "Keep the port on loopback"

    Don't edit the rendered file to publish on another address. vLLM's
    `/health` and `/metrics` routes answer without the key, and Ollama answers
    every route without one.

## Tear down

`teardown` removes what the deploy created:

```pyi
asyncio.run(ComposeTarget().teardown(entry))
```

It runs `docker compose down --volumes --remove-orphans` on the entry's
project. That removes the containers, the network, and the model cache volume,
so the next deploy downloads the weights again. Pulled images stay, because
other projects can use them. The project is named from the entry, so a new
`ComposeTarget` in a new process can tear down a deploy. Teardown doesn't need
`VLLM_API_KEY`, and with nothing deployed it does nothing.

The scripted target tears down the same way:

```python
asyncio.run(scripted.teardown(entry))
print(scripted.engine.served)
```

```text
set()
```

## Other targets

`ComposeTarget` is the only deploy target. To serve somewhere else, write a
deploy target as [Writing a connector](../connectors.md#deploy-target) shows.

## Next steps

- [Writing a connector](../connectors.md#deploy-target): add a deploy target.
- [Inference infra](../design.md#inference-infra) in the design: the gates, the
  benchmark, and the Compose target in full.
- [API reference](../reference/serving.md): `ComposeTarget`, `ModelEntry`,
  `load_models`, and the errors.
