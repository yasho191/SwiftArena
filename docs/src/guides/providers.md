# Model providers

`LiteLLMBackend` calls a model through [LiteLLM](https://docs.litellm.ai/docs/providers),
which reaches hosted APIs such as OpenAI, Anthropic, Gemini, and Groq, and
self-hosted servers such as vLLM, SGLang, and Ollama. This page shows how to
name a model, pass its key, choose how it gets structured output, set retries,
and read the tokens each call spent.

## Name a model

The first argument is a LiteLLM model string: LiteLLM's route for the provider,
a slash, and the model as that provider names it.

```python
from swiftarena import LiteLLMBackend

hosted = LiteLLMBackend("anthropic/claude-haiku-5-5", api_key_env="ANTHROPIC_API_KEY")
local = LiteLLMBackend("ollama_chat/qwen2.5:0.5b", api_base="http://127.0.0.1:11434")
```

- `api_key_env` names the environment variable that holds the key. The backend
  reads it on every call, so a backend is built without the key, and its spec
  records the variable's name, never the key. A call with the variable unset
  raises `ValueError: set ANTHROPIC_API_KEY to the key
  'anthropic/claude-haiku-5-5' calls with`.
- `api_base` is the server's address, which a self-hosted server needs. With
  `api_base` and no `api_key_env`, the backend sends a placeholder key, so a
  key in your environment, such as `OPENAI_API_KEY`, never reaches that
  server.
- With neither, LiteLLM finds the credentials the way its provider docs
  describe, such as `OPENAI_API_KEY` for `openai/` or the AWS credential chain
  for `bedrock/`. The spec then doesn't say where the key came from, so name
  `api_key_env` for any provider that takes a key.

Each model string that the provider contract suite runs on, and the LiteLLM
version it passed on:

--8<-- "README.md:providers"

A row shows a run only when CI recorded one for exactly that case, so a model
string reads "not yet run" until then. Other model strings work too: the table
lists what was proved, not what is allowed.

## Make a call

A judge calls its backend for you. To call one directly, pass `complete` the
messages and a pydantic model for the reply. It returns an `Output`, whose
`value` is the parsed reply and whose `usage` holds the tokens the call spent.

This example passes `acompletion`, which takes the place of LiteLLM's
`acompletion`. `ScriptedEngine.complete`, from `swiftarena.testing.serving`,
answers through LiteLLM's mock response, so LiteLLM still builds and checks the
request but nothing leaves the process. To call a running Ollama, leave out
`acompletion`.

```python
import asyncio

from pydantic import BaseModel

from swiftarena import Message
from swiftarena.testing.serving import ScriptedEngine


class Answer(BaseModel):
    answer: int


engine = ScriptedEngine(api_key_env=None)
engine.served.add("qwen2.5:0.5b")

backend = LiteLLMBackend(
    "ollama_chat/qwen2.5:0.5b", api_base="http://127.0.0.1:11434", acompletion=engine.complete
)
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

## Call a server you deploy

`ComposeTarget.deploy` returns an `Endpoint`, whose three fields are the
backend's `model`, `api_base`, and `api_key_env`. It names the model through
LiteLLM's `openai/` route, because the deploy gates and the benchmark call the
same OpenAI-compatible routes:

```python
from swiftarena import Endpoint

endpoint = Endpoint("openai/Qwen/Qwen2.5-7B-Instruct", "http://127.0.0.1:8000/v1", "VLLM_API_KEY")
vllm = LiteLLMBackend(
    endpoint.model, api_base=endpoint.api_base, api_key_env=endpoint.api_key_env
)
```

[Serving open models](serving.md) covers the deploy. A server that you run
yourself works the same way: `openai/` and the server's `/v1` address for any
OpenAI-compatible server, or LiteLLM's route for it, such as `hosted_vllm/` or
`ollama_chat/`.

## Choose a structured-output strategy

`strategy` decides how the backend asks for a reply that fits the output type:

- `json_schema`, the default, sends the schema as a strict `response_format`
  and reads the reply's content. LiteLLM translates it for providers whose API
  differs, such as Anthropic and Gemini. Every case in the table uses it.
- `json_object` turns on JSON mode, adds the schema to the system prompt, and
  reads the reply's content. Use it for a model with JSON mode but no schemas.
  Use it too for an output type with a `dict` field, because strict mode needs
  every object closed.
- `tool_call` forces one function call whose parameters are the schema, and
  reads its arguments. Use it for a model that supports forced function calls
  but not response formats.

You choose the strategy, and the spec records it. The backend doesn't guess it
from LiteLLM's model list, because a guess would change the request whenever
LiteLLM changes its list. Each strategy leaves constraint keywords such as
`minimum` and `pattern` out of the schema it sends, because providers support
them unevenly. Pydantic still enforces them when it parses the reply.
[Provider compatibility](../design.md#provider-compatibility) has the details.

## Set generation parameters and timeouts

```python
backend = LiteLLMBackend(
    "ollama_chat/qwen2.5:0.5b",
    api_base="http://127.0.0.1:11434",
    params={"temperature": 0, "max_tokens": 256},
    timeout=60.0,
)
```

- `params` goes into every request with LiteLLM's OpenAI-style names, which
  LiteLLM translates for each provider. A parameter that the provider doesn't
  take raises `BackendError` before any request, because the backend keeps
  LiteLLM's `drop_params` off: a dropped parameter would change the request
  without telling you. `params` can't override `model`, `messages`, or the
  fields that the strategy sets.
- `params` is part of the spec, so changing it makes a new labeler
  configuration, and a run directory from the old one raises
  `ResumeConflictError`.
- `timeout` is the limit in seconds for each request, 120 by default. A request
  that times out is retried.
- `acompletion` replaces LiteLLM's `acompletion` for every call, as in the
  example above. It isn't part of the spec.

## Retry failed calls

The backend retries an error whose `retryable` is true:

- `TransientBackendError`: a rate limit, a timeout, a connection error, or
  status 408, 409, or 5xx.
- `OutputParseError`: a reply that fails validation as the output type, or that
  has no content, no function call, or no choices.

Anything else LiteLLM raises becomes `BackendError`, which is not retried: a
rejected key, a bad request, a missing model, a prompt over the context window,
or a parameter the provider doesn't take, because each fails the same way every
time. All three are `ItemError`s, so a dataset run records the item as failed
and moves on. An error's message never carries the key, even when a provider
echoes it. [Errors](../design.md#errors) has the whole tree.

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

backend = LiteLLMBackend(
    "ollama_chat/qwen2.5:0.5b",
    api_base="http://127.0.0.1:11434",
    retry=RetryPolicy(max_attempts=6, base_delay=2.0, max_delay=60.0),
)
```

After failed attempt `n`, the policy waits a random time between zero and
`min(max_delay, base_delay * 2 ** (n - 1))` seconds. The defaults are 4
attempts, a 1-second base, and a 30-second cap. `RetryPolicy(max_attempts=1)`
turns retries off. LiteLLM's own retries, and the provider SDKs' under it, are
off, so this is the only retry layer. `retry` and `timeout` are runtime
settings, so changing them resumes a run directory instead of conflicting with
it.

## Prove a model string

A model string enters the table with a contract case and leaves "not yet run"
only with a passing run of `BackendContract`, the provider contract suite in
`swiftarena.testing.contracts`. The suite checks that a reply follows a schema
the prompt never names, that it reports its tokens, that a rejected key raises
an error that isn't retried, that an unreachable endpoint raises one that is,
and that the spec rebuilds the backend. [Contract tests](../design.md#contract-tests)
lists each test.

`tests/contract/cases.yaml` holds the cases: the backend's arguments for each
model string. `tests/contract/test_providers.py` runs the suite on each, and
`.github/workflows/contract.yml` runs that in CI. The `ollama` cases run on
`qwen-05b`, deployed by `ComposeTarget`, on every pull request, every push to
`main`, and nightly. The `hosted` cases run nightly, each with a repository
secret named after its key variable, and skip when the secret isn't set. To add
a hosted case:

1. Add the model string and its arguments to the `hosted` group in
   `tests/contract/cases.yaml`, from the provider's docs. For a new key
   variable, pass the secret to the hosted step of the workflow. Render the
   table, which now shows the case as not yet run.
2. The next passing run writes `passed.json`, with the LiteLLM version it ran
   on, into the workflow's `contract-results` artifact. Copy it over
   `tests/contract/passed.json`, render the table, and commit both files:

    ```bash
    python scripts/render_providers.py
    ```

`python scripts/render_providers.py --check` runs in the tests. It fails when
the table differs from the cases and the recorded runs, or when a recorded run
matches no case. Changing a case means removing its recorded run, so the case
shows as not yet run until a new run passes. A row keeps the LiteLLM version it
passed on, so after a LiteLLM upgrade the table still says what was proved, on
what.

## Providers LiteLLM doesn't reach

For an API that LiteLLM doesn't support, write a backend as
[Writing a connector](../connectors.md#backend) shows. It keeps the same
retries, parsing, and records, because the base class owns them.

## Next steps

- [Serving open models](serving.md): deploy vLLM or Ollama and get an
  `Endpoint` for it.
- [Judges and rewards](judges.md): pass a backend to a judge.
- [Backends](../design.md#backends) in the design: the interface and its rules.
- [API reference](../reference/backends.md): `Backend` and `LiteLLMBackend`.
