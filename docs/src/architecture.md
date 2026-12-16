# Architecture

Three sections show the core in diagrams. Each one answers a single question.
Read the "Notice" box under each diagram. It points out the design decision the
picture shows. [Design](design.md) holds the interfaces and tables behind each
picture. The harness that is being built on this core has its own
[architecture](harness.md#architecture).

## Reaching every inference provider

One backend class. A provider is a LiteLLM model string, not a new class.
See [Provider compatibility](design.md#provider-compatibility) in the design.

```mermaid
flowchart LR
  user["LiteLLMBackend('anthropic/claude-haiku-5-5',<br/>api_key_env='ANTHROPIC_API_KEY')"] --> strat
  strat{"strategy, from the spec"}
  strat --> s1["json_schema<br/>strict response_format"]
  strat --> s2["json_object<br/>JSON mode + schema in prompt"]
  strat --> s3["tool_call<br/>forced function call"]
  s1 & s2 & s3 --> litellm["LiteLLM<br/>routes · translates · no drop_params · no retries"]
  litellm --> parse["pydantic validation<br/>OutputParseError if invalid"]
  litellm -- "provider errors" --> errors["BackendError tree<br/>retried only when transient"]
  contract["BackendContract<br/>Ollama in CI · hosted nightly"] -. "a model string shows a pass<br/>only on the LiteLLM version it passed on" .-> table[("README provider table")]
```

!!! note "Notice"

    - Structured output is a strategy table. A model with an unusual API takes
      a different strategy, not a new branch.
    - LiteLLM sits inside the backend, so retries, parsing, usage, and the
      error tree are the same for every provider.
    - The table shows a run only for a model string that passed the contract
      suite, so the compatibility list is never a guess.

## Every connector fills in the same template

Three families of connectors. Each family has one abstract base. The base owns
the parts that must never be skipped, and an integration writes only the hooks.
See [Connectors](design.md#connectors) in the design, and the
[connector guide](connectors.md) for a skeleton of each family.

```mermaid
flowchart LR
  subgraph base["Family base: you never override these"]
    direction TB
    b1["Backend.complete<br/>retry · parse · usage"]
    b2["Sandbox.run / session<br/>pinned image · limits · timeout · teardown"]
    b3["DeployTarget.deploy<br/>render · apply · security gates"]
  end
  subgraph hooks["Hooks: the only code an integration writes"]
    direction TB
    h1["_complete"]:::you
    h2["_create · _write · _exec · _destroy"]:::you
    h3["_render · _apply · _endpoint · _destroy"]:::you
  end
  b1 --> h1
  b2 --> h2
  b3 --> h3
  hooks --> contract["family contract suite<br/>subclass it, pass it"]:::good
  contract --> reg["registry entry<br/>BUILTINS · optional extra"]
  classDef you fill:#e8f0fe,stroke:#1a73e8,color:#1f2328
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
```

!!! note "Notice"

    - Retries, error mapping, and the security gates live once, in the base. A
      new integration cannot forget them.
    - A contract suite earns a registry entry. A new integration's test module
      subclasses its family's contract and supplies a `connector` fixture. The
      fixture returns a factory, so the suite can open a second handle onto one
      deploy, or make a backend with a fault injected.

```mermaid
flowchart TB
  caller["any code that runs untrusted commands"] --> sb["Sandbox<br/>run(Job) → JobResult<br/>session(image, limits)"]
  sb --> docker["DockerSandbox<br/>local socket or ssh:// host<br/>--network none · read-only root"]
  docker --> probe["contract suite<br/>egress probe · limits · fresh per session"]:::good
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
```

!!! note "Notice"

    - There is no switch that turns networking on. Each sandbox proves its
      isolation with an egress probe in its contract suite. If the probe can
      connect, that implementation doesn't ship.

## Our open-source inference infra

One YAML file describes every model we serve. A deploy target renders its own
files from it and passes three gates.
See [Inference infra](design.md#inference-infra) in the design.

```mermaid
flowchart TB
  yaml[("infra/models.yaml<br/>model · engine · GPU · context · tokenizer · bench baseline")] --> dt["DeployTarget.deploy(model)<br/>render → apply → gates"]
  dt --> compose["ComposeTarget<br/>vLLM on GPU · Ollama on CPU/Mac<br/>127.0.0.1 only"]
  compose --> gates{"three gates"}
  gates --> c1["anonymous request refused<br/>or keyless on loopback"] & c2["keyed structured call<br/>reports output tokens"] & c3["GuideLLM bench<br/>meets baseline"]
  gates -- "any gate fails" --> down["teardown"]:::bad
  c1 & c2 & c3 --> prov(["Endpoint → LiteLLMBackend"]):::good
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - Private by default. Compose publishes ports on `127.0.0.1` only. vLLM
      requires its API key. Ollama has no key auth, so its anonymous gate
      requires a loopback address instead.
    - The gates are part of the `DeployTarget` template. A deploy that fails one
      is torn down, so nothing is left half verified.
