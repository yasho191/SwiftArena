# Model providers

`OpenAIBackend` calls any OpenAI-compatible chat completions API, hosted or
self-hosted. This page shows how to point it at a provider, choose how it gets
structured output, set retries, and read the tokens each call spent.

## Call a registered provider

`PROVIDERS` holds the providers that passed the provider contract suite. Pass
one's name as `provider`:

```python
from swiftarena import OpenAIBackend

backend = OpenAIBackend("qwen2.5:0.5b", provider="ollama")
print(backend.provider)
```

```text
Provider(name='ollama', base_url='http://127.0.0.1:11434/v1', api_key_env=None, structured_output='json_schema')
```

Each registered provider and the contract run that proved it:

--8<-- "README.md:providers"

`provider` defaults to `"openai"`. A provider with a key variable reads the key
from the environment when you construct the backend. If the variable is unset,
construction raises `ValueError: set OPENAI_API_KEY or pass api_key for
'openai'`. An `api_key` argument takes precedence over the variable. A name
that isn't registered raises `ValueError: unknown provider 'groq'; known:
['ollama', 'openai']`.

## Make a call

A judge calls its backend for you. To call one directly, pass `complete` the
messages and a pydantic model for the reply. It returns an `Output`, whose
`value` is the parsed reply and whose `usage` holds the tokens the call spent.

This example sends its requests to `ScriptedEngine`, an in-memory
OpenAI-compatible server from `swiftarena.testing.serving`, through
`http_client`, so it runs offline. To call a running Ollama, leave out
`http_client`.

```python
import asyncio

import httpx2
from pydantic import BaseModel

from swiftarena import Message, OpenAIBackend
from swiftarena.testing.serving import ScriptedEngine


class Answer(BaseModel):
    answer: int


engine = ScriptedEngine(api_key_env=None)
engine.served.add("qwen2.5:0.5b")
offline = httpx2.AsyncClient(transport=httpx2.MockTransport(engine.answer))

backend = OpenAIBackend("qwen2.5:0.5b", provider="ollama", http_client=offline)
output = asyncio.run(backend.complete([Message.user("What is 2 + 2?")], Answer))
print(output.value)
print(output.usage)
```

```text
answer=4
input_tokens=8 output_tokens=16
```

`Usage` holds the input and output tokens that the provider reported. A
provider that reports none gives `Usage()`, with both counts at zero. When a
call is retried, `usage` adds up every attempt that returned text, including
replies that failed to parse. `Usage` values add with `+`.

## Call an unregistered server

A server that isn't in `PROVIDERS` works through a `Provider` that you build.
It names the base URL, the environment variable that holds the key, and the
structured-output strategy. A keyless local server takes `api_key_env=None`.

=== "Self-hosted vLLM"

    ```python
    from swiftarena import Provider

    vllm = Provider(
        name="vllm",
        base_url="http://127.0.0.1:8000/v1",
        api_key_env="VLLM_API_KEY",
        structured_output="json_schema",
    )
    ```

    This is the provider that `ComposeTarget` returns for a vLLM entry. See
    [Serving open models](serving.md).

=== "Hosted Groq"

    ```python
    from swiftarena import Provider

    groq = Provider(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        api_key_env="GROQ_API_KEY",
        structured_output="json_schema",
    )
    ```

    Groq is a candidate, not yet registered. It joins `PROVIDERS` once a
    nightly contract run passes it.

Pass the provider to the backend, as in
`OpenAIBackend("Qwen/Qwen2.5-7B-Instruct", provider=vllm)`. Construction reads
the key from `VLLM_API_KEY`. The base URL is always explicit, so
`OPENAI_BASE_URL` can't redirect a run.

To reach a registered provider at another address, pass `base_url`. The backend
keeps the provider's key variable and strategy:

```python
backend = OpenAIBackend("qwen2.5:0.5b", provider="ollama", base_url="http://127.0.0.1:11500/v1")
```

A backend's spec records the provider by name when it is registered, and the
whole `Provider` otherwise. It never records the key. See
[Components and specs](../design.md#components-and-specs).

## Choose a structured-output strategy

`structured_output` decides how the backend asks for a reply that fits the
output type:

- `json_schema` sends the schema as a strict `response_format` and reads the
  reply's content. Use it when the server supports JSON-schema response
  formats. Both registered providers use it.
- `json_object` turns on JSON mode, adds the schema to the system prompt, and
  reads the reply's content. Use it for a server that has JSON mode but takes no
  schema. Use it too for an output type with a `dict` field, because strict
  mode needs every object closed.
- `tool_call` forces one function call whose parameters are the schema, and
  reads its arguments. Use it for a server that supports forced function calls
  but not response formats.

Each strategy leaves constraint keywords such as `minimum` and `pattern` out of
the schema it sends, because providers support them unevenly. Pydantic still
enforces them when it parses the reply. A registered provider's strategy is the
one its contract run proved. For an unregistered server, pick the one its docs
describe. [Provider compatibility](../design.md#provider-compatibility) has the
details.

## Set generation parameters and timeouts

```python
backend = OpenAIBackend(
    "qwen2.5:0.5b",
    provider="ollama",
    params={"temperature": 0, "max_tokens": 256},
    timeout=60.0,
)
```

- `params` goes into every request body unchanged. Names that differ between
  providers, such as `max_tokens` and `max_completion_tokens`, are your choice.
  `params` can't override `model`, `messages`, or the fields that the strategy
  sets.
- `params` is part of the spec, so changing it makes a new labeler
  configuration, and a run directory from the old one raises
  `ResumeConflictError`.
- `timeout` is the limit in seconds for each request, 120 by default. A request
  that times out is retried.
- `http_client` takes an `httpx2.AsyncClient`, for a proxy or custom TLS. The
  backend still sets the URL, the key, the timeout, and retries. You own the
  client and close it.

## Retry failed calls

The backend retries an error whose `retryable` is true:

- `TransientBackendError`: status 408, 409, 429, or 5xx, or a connection error,
  including a timeout.
- `OutputParseError`: a reply that fails validation as the output type, or that
  has no content, no function call, or no choices.

Any other status, such as 400, 401, 403, or 404, raises `BackendError`, which is
not retried, because a bad key or a bad request fails the same way every time.
All three are `ItemError`s, so a dataset run records the item as failed and
moves on. [Errors](../design.md#errors) has the whole tree.

The base class runs the retries, so `ScriptedBackend` from `swiftarena.testing`
shows them offline. Its first reply here fails to parse, and the second fits:

```python
from swiftarena.testing import ScriptedBackend

flaky = ScriptedBackend(["four", {"answer": 4}], input_tokens=8, output_tokens=2)
output = asyncio.run(flaky.complete([Message.user("What is 2 + 2?")], Answer))
print(len(flaky.calls), output.value, output.usage)
```

```text
2 answer=4 input_tokens=16 output_tokens=4
```

Pass a `RetryPolicy` to change the attempts and the backoff:

```python
from swiftarena import RetryPolicy

backend = OpenAIBackend(
    "qwen2.5:0.5b",
    provider="ollama",
    retry=RetryPolicy(max_attempts=6, base_delay=2.0, max_delay=60.0),
)
```

After failed attempt `n`, the policy waits a random time between zero and
`min(max_delay, base_delay * 2 ** (n - 1))` seconds. The defaults are 4
attempts, a 1-second base, and a 30-second cap. `RetryPolicy(max_attempts=1)`
turns retries off. The OpenAI SDK's own retries are off, so this is the only
retry layer. `retry` and `timeout` are runtime settings, so changing them
resumes a run directory instead of conflicting with it.

## Register a provider

A provider joins `PROVIDERS` only with a passing run of `BackendContract`, the
provider contract suite in `swiftarena.testing.contracts`. The suite checks
that a reply follows a schema the prompt never names, that it reports its
tokens, that a rejected key raises an error that isn't retried, that an
unreachable endpoint raises one that is, and that the spec rebuilds the backend.
[Contract tests](../design.md#contract-tests) lists each test.

`tests/contract/test_providers.py` runs the suite, and
`.github/workflows/contract.yml` runs that in CI. The Ollama case deploys
`qwen-05b` with `ComposeTarget` on every pull request, every push to `main`,
and nightly. The hosted cases run nightly, each with a repository secret named
after its key variable, and skip when the secret isn't set. To propose a hosted
provider:

1. Add a case to `HOSTED` in `tests/contract/test_providers.py`, with the base
   URL, key variable, strategy, and model that the provider's docs give, and
   pass the key's secret to the hosted step of the workflow. The provider is
   now a candidate, as Groq, Together, OpenRouter, and Gemini are.
2. When a nightly run passes it, the run's log names the candidate. Add the
   provider to `PROVIDERS` in `swiftarena/backends/providers.py`.
3. The next passing run writes `passed.json` into the workflow's
   `contract-results` artifact. Copy it over `tests/contract/passed.json`,
   render the table, and commit both files:

    ```bash
    python scripts/render_providers.py
    ```

`python scripts/render_providers.py --check` runs in the tests. It fails when
the table differs from `PROVIDERS` and the recorded runs, or when a recorded run
no longer matches its entry. Changing an entry means removing its recorded run,
so the entry shows as unverified until a new run passes. `openai` shows as unverified because it
predates the suite.

## Providers that aren't OpenAI-compatible

`OpenAIBackend` reaches only OpenAI-compatible APIs. `LiteLLMBackend` is planned
as [N.1](../roadmap.md#n1-litellmbackend), to reach Anthropic, Bedrock, Vertex,
and the rest through LiteLLM. It isn't built yet. To reach another API today,
write a backend as [Writing a connector](../connectors.md#backend) shows.

## Next steps

- [Serving open models](serving.md): deploy vLLM or Ollama and get a `Provider`
  for it.
- [Judges and rewards](judges.md): pass a backend to a judge.
- [Backends](../design.md#backends) in the design: the interface and its rules.
- [API reference](../reference/backends.md): `OpenAIBackend`, `Provider`, and
  `PROVIDERS`.
