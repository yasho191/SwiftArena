# Architecture

SwiftArena is a harness for inference optimization research. AI researchers
propose optimizations, the harness runs them as experiments on real hardware,
a referee verifies each one, and verified wins move toward production. It runs
on Kubernetes as a control plane and a data plane.

You bring the agents and what makes them good at the job: Claude Code or Codex,
your models, and your own skills, subagents, hooks, and MCP servers as plugins.
The platform orchestrates the rest.

The harness is being built. These diagrams show the target design, and the
[harness design](harness.md) holds the interfaces, protocols, and roadmap behind
each one. The last part shows the core that already ships. Read the "Notice"
box under each diagram for the decision it shows.

## The harness at a glance

The control plane decides what runs. The data plane runs it.

```mermaid
flowchart LR
  subgraph users["People and tools"]
    ui["Browser"]
    cli["CLI and outside proposers<br/>OpenEvolve, scripts"]
  end
  subgraph cp["Control plane"]
    api["API and UI<br/>campaigns, experiments, leaderboard"]
    sched["Scheduler<br/>tasks, budgets, retries"]
    referee["Referee<br/>verification protocol and reports"]
    gw["Model gateway<br/>LiteLLM proxy, metered"]
    pg[("Postgres<br/>state")]
    s3[("Object storage<br/>candidates, traces, reports")]
  end
  kueue["Kubernetes API<br/>and Kueue queues"]
  subgraph dp["Data plane: Kubernetes Jobs"]
    rs["Researcher sessions<br/>your agents and plugins"]
    stages["Stage Jobs<br/>correctness, micro, integration, e2e"]
    bench["Benchmark pool<br/>whole devices, tainted nodes"]
  end
  subgraph hw["Hardware"]
    nv["NVIDIA GPUs"]
    trn["Trainium 2"]
    later["TPUs, NPUs later"]
  end
  ui --> api
  cli --> api
  api --> pg
  api --> s3
  sched --> pg
  referee --> pg
  sched --> kueue
  kueue --> rs
  kueue --> stages
  stages --> bench
  bench --> nv
  bench --> trn
  bench -.-> later
  rs -- "pull tasks, submit experiments" --> api
  rs -- "model calls" --> gw
  stages -- "reports, through relay logs" --> referee
  classDef plane fill:#eef3fc,stroke:#3b6fd8,color:#1f2328
  class api,sched,referee,gw plane
```

!!! note "Notice"

    - The control plane owns every decision: what runs, on which hardware,
      within which budget, and whether a result counts. The data plane holds no
      state worth keeping.
    - Nothing connects into a running pod. Pods pull their task and push
      results, and pods that run candidate code have no network at all.
    - One campaign can target several kinds of hardware. Each target is a
      connector, so Trainium 2 and later TPUs and NPUs plug in the same way.

See [Architecture](harness.md#architecture) in the harness design for every
channel and how it authenticates.

## A campaign, end to end

A campaign fixes the model, the goal, the workload, the hardware, and the
budget before any experiment runs.

```mermaid
sequenceDiagram
  autonumber
  actor Owner
  participant API as Control plane
  participant R as Researchers
  participant D as Data plane
  participant Ref as Referee
  Owner->>API: create campaign: model, goal, workload trace, targets, budget
  API->>D: measure the pinned baseline on each target
  D-->>API: baseline report
  API->>R: start researcher sessions with the brief
  loop until the budget is spent
    R->>API: read notebook and leaderboard
    R->>D: try ideas in the playground
    R->>API: submit an experiment: candidate and hypothesis
    API->>D: dispatch stage Jobs, cheapest first
    D-->>Ref: stage reports
    Ref->>API: verdict per target
    API-->>R: verdict, leaderboard update
  end
  Owner->>API: review verified wins
  API->>D: confirm on a second device, then promote
```

!!! note "Notice"

    - The goal and its minimum effect are registered before the first
      experiment, so a campaign can't move its own goalposts.
    - Researchers iterate freely in the playground. Only a submitted experiment
      counts, and the harness reruns it from scratch.

## What you bring, what the platform runs

A researcher is a coding agent you already use, with plugins you push. The
platform starts it on the right device, meters it, and judges what it submits.

```mermaid
flowchart LR
  subgraph you["You bring"]
    spec["Researcher spec<br/>agent, model, instructions"]
    plug["Plugins<br/>skills, subagents, hooks, MCP servers"]
  end
  reg[("Plugin store<br/>pinned by digest")]
  subgraph pod["Researcher pod"]
    lab["swiftarena-lab plugin<br/>built in"]
    agent["Claude Code or Codex"]
  end
  subgraph plat["The platform runs"]
    sch["Scheduler<br/>devices, budgets, deadlines"]
    gw["Model gateway<br/>metered"]
    ref["Referee and leaderboard"]
  end
  plug -- "swiftarena plugin push" --> reg
  spec --> sch
  sch -- "starts the session" --> pod
  reg -- "mounted read-only" --> agent
  lab --> agent
  agent -- "model calls" --> gw
  agent -- "swiftarena lab submit" --> ref
```

!!! note "Notice"

    - A plugin is a directory in the Claude Code plugin layout. Claude Code loads
      all of it. Codex loads its skills and local MCP servers, and the session
      records what it skipped.
    - Plugins run inside the researcher pod with its rights: the API and the
      gateway, nothing else. They can't extend a budget or read the referee.
    - Every experiment records the plugin digests behind it, so the leaderboard
      can compare one set of skills against another.
    - The [plugin design](harness.md#plugins) holds the loading table and the rules.

## How researchers collaborate

Researchers are existing coding agents. They share findings, never the referee.

```mermaid
flowchart TB
  subgraph team["Researchers in one campaign"]
    a["Claude Agent SDK"]
    b["Codex"]
    c["Evolutionary search<br/>OpenEvolve"]
  end
  nb[("Notebook<br/>shared findings")]
  lb["Leaderboard<br/>verified results only"]
  exp[("Experiments<br/>with parent links")]
  hidden["Referee internals<br/>hidden tests, seeds, references"]:::secret
  a & b & c -- "read and write" --> nb
  a & b & c -- "submit, naming parents" --> exp
  exp --> lb
  lb -- "read" --> a & b & c
  hidden -. "never visible" .- team
  classDef secret fill:#fdecea,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - An experiment names the experiments it builds on, across researchers, so
      the lineage of every win is on record.
    - A researcher sees verdicts and reports, never the hidden tests or seeds
      that produced them.

## How the referee verifies an optimization

Each experiment climbs a ladder of stages and stops at the first one it fails,
so most candidates die cheaply.

```mermaid
flowchart LR
  sub["Submitted"] --> st["static<br/>what does it touch?"]
  st --> co["correctness<br/>numerics, edge shapes, anti-cheat"]
  co --> mi["micro<br/>interleaved A/B, noise bar"]
  mi --> ig["integration<br/>built into the pinned engine"]
  ig --> e2e["e2e<br/>serving benchmark on the trace"]
  e2e --> at["attribution<br/>predicted vs measured gain"]
  at --> cf["confirm<br/>second device"]
  cf --> ok["Verified"]:::good
  ok -.-> pr["Promotion<br/>shadow or canary, later"]
  st & co & mi & ig & e2e --> rj["Rejected or no gain"]:::bad
  at --> rj
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fdecea,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - A kernel that is 3 times faster alone can move end-to-end throughput by a
      few percent. Attribution compares the gain the op's share of step time
      predicts with the gain the serving benchmark measures, and explains the
      gap.
    - A stage that the candidate's own code could tamper with can reject a
      candidate but never accept one.

See [The referee](harness.md#referee) for each stage's protocol.

## Scheduler and workers

The scheduler turns campaigns into Kubernetes Jobs. Every Job runs one task and
reports back.

```mermaid
flowchart LR
  subgraph cp["Control plane"]
    tasks[("Tasks in Postgres<br/>id from input fingerprint")]
    sched["Scheduler<br/>reconcile loop"]
  end
  subgraph kq["Kueue"]
    lq["LocalQueue per campaign"]
    cq["ClusterQueue per team and work class"]
    fl["Flavors per pool<br/>nvidia-h100, trn2, cpu"]
  end
  subgraph pools["Node pools"]
    dev["Dev pool<br/>researchers, integration"]
    benchp["Benchmark pool<br/>one bench slot per node"]
    cpu["Compile pool<br/>CPU"]
  end
  tasks --> sched
  sched -- "create Job" --> lq
  lq --> cq --> fl
  fl --> dev & benchp & cpu
  dev & benchp & cpu -- "heartbeat, report" --> sched
```

!!! note "Notice"

    - A task's id comes from its inputs, so a crashed scheduler adopts the Jobs
      it already created instead of running them twice.
    - Benchmarks get whole devices on tainted nodes, and the baseline runs
      interleaved with the candidate on the same device. Same-model devices
      differ by several percent, so nothing compares runs across nodes.
    - Kueue enforces each team's quota and shares idle capacity fairly.

See [Scheduler and workers](harness.md#scheduler) for leases, retries, budgets,
and preemption.

## Hardware targets

A target describes one kind of hardware: how to request it, which engine and
kernel languages it runs, and how to lock it down for a benchmark.

```mermaid
flowchart TB
  t["Target connector"]
  t --> nv["NVIDIA<br/>nvidia.com/gpu, vLLM<br/>Triton, CUDA"]
  t --> trn["Trainium 2<br/>aws.amazon.com/neuron<br/>vllm-neuron, NKI"]
  t -.-> tpu["TPU, later<br/>XLA, Pallas"]
  t -.-> npu["Other NPUs, later"]
```

!!! note "Notice"

    - NVIDIA with vLLM ships first. Trainium 2 is designed in from the start
      and ships second.
    - One experiment can be verified on several targets, so a change tuned for
      one chip is checked on the others before it counts.

## Deployment on Kubernetes

One Helm chart installs the control plane. The cluster provides the devices.

```mermaid
flowchart TB
  subgraph cluster["Kubernetes cluster"]
    subgraph sys["swiftarena-system"]
      cpd["API, UI, scheduler, gateway"]
      db[("Postgres, or external")]
      obj[("SeaweedFS, or any S3")]
    end
    subgraph team["One namespace per team"]
      jobs["Researcher and stage Jobs"]
    end
    kueue["Kueue"]
    ops["NVIDIA GPU Operator<br/>Neuron device plugin"]
    ds["Node DaemonSets<br/>clock lock, telemetry"]
  end
  idp["Your OIDC provider"]
  cpd -- "login" --> idp
  cpd --> kueue --> jobs
  ops --> jobs
  ds --> jobs
```

!!! note "Notice"

    - Private by default. Services are cluster-internal, and the UI and API are
      reached through an Ingress that requires login, or a port-forward.
      Postgres and object storage are never exposed outside the cluster.
    - People log in through your OIDC provider. Worker pods prove who they are
      with pod-bound tokens. The server won't start without auth configured.
    - A single GPU machine without Kubernetes runs the same harness through the
      Docker executor, for development and first campaigns.

See [Deployment](harness.md#deployment) and [Security](harness.md#security).

## The core the harness builds on

These parts ship today. The harness reuses them.

### Reaching every inference provider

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

### Every connector fills in the same template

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

### Our open-source inference infra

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
