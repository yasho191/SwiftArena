# Architecture

SwiftArena is a harness for inference optimization research. AI researchers
propose optimizations, the harness runs them as experiments on real hardware,
the evaluators verify each one on accuracy and performance, and verified wins move
toward production. It runs on AWS as a control plane and a data plane: Amazon
EKS for both, Amazon S3 for results and artifacts, DynamoDB for state, and
Amazon Bedrock for the researchers' models.

You bring the agents and what makes them good at the job: Claude Code or Codex,
the Bedrock models they use, and your own skills, subagents, hooks, and MCP servers as plugins.
The platform orchestrates the rest.

The harness is being built. These diagrams show the target design, and the
[harness design](harness.md) holds the interfaces, protocols, and roadmap behind
each one. The campaign and evaluator API, the executor's manifest checks,
the S3 artifact store, and the AWS clients exist; the evaluation stages, the scheduler, and the
researchers come next. The last part shows the core that already ships. Every diagram uses
the same colors: purple for the control plane, teal for the data plane, amber
for hardware, and blue for what you bring.

## The harness at a glance

The control plane decides what runs. The data plane runs it.

![SwiftArena architecture on AWS. People and tools reach the control plane's API through an internal ALB. The control plane holds the evaluator service, scheduler, leaderboard, and model gateway, with Amazon S3 and DynamoDB, and the model gateway reaches Amazon Bedrock. The scheduler creates JobSets through Kueue on Amazon EKS. The benchmark pool runs a model deployment and an evaluator per engine stage, and evaluators upload reports to S3. The dev pool runs researcher sessions with your agents and plugins. The pools run on EC2 P5, P6, and G6e instances with NVIDIA GPUs and on Trn2 instances, with Inferentia 2 later.](images/architecture.svg){ .arch-hero }

!!! note "Notice"

    - The control plane owns every decision: what runs, on which hardware,
      within which budget, and whether a result counts. The data plane holds no
      state worth keeping.
    - Nothing connects into a running pod from outside. A model deployment
      takes requests only from its own evaluator, and has no egress.
    - A task is done when its report is in S3. Evaluators upload through a
      presigned URL for one key, so no data-plane pod holds AWS credentials.
    - Researcher pods reach Amazon Bedrock only through the gateway, which
      signs with its own role, so no pod that runs agent code holds an AWS
      credential, and every token is metered from Bedrock's own counts.
    - One campaign can target several kinds of hardware. Each target is a
      connector, so Trainium 2, and later Inferentia 2, plug in the same way.

See [Architecture](harness.md#architecture) in the harness design for every
channel and how it authenticates.

## Life of an experiment

A researcher proposes an experiment. The scheduler deploys the model with the
candidate in it, an evaluator benchmarks it on both axes, and the report lands
in S3. The report's arrival is what completes the task.

```mermaid
sequenceDiagram
  autonumber
  participant R as Researcher
  participant API as API
  participant S as Scheduler
  participant K as EKS and Kueue
  participant M as Model deployment
  participant E as Evaluator
  participant B as Amazon S3
  participant Q as Amazon SQS
  participant Ref as Evaluator service
  R->>API: submit an experiment: candidate, hypothesis, parents
  API->>S: one task per stage and target
  S->>K: create a JobSet: model deployment and evaluator
  K->>M: admit, start on a benchmark node, whole GPU
  K->>E: start on the CPU pool, same zone
  loop ABBA turns, baseline and candidate
    E->>M: the evaluator's accuracy eval, then the workload
    M-->>E: responses, timed outside the engine
  end
  E->>API: ask for an upload URL, with its pod token and lease epoch
  API-->>E: a presigned URL for exactly its report key
  E->>B: upload report.json, written once
  B-->>Q: object-created event
  Q-->>S: the task is done
  S->>Ref: the report is ready
  Ref->>API: verdict on accuracy and performance
  API-->>R: verdict and summary
```

!!! note "Notice"

    - The model deployment runs the candidate's code, so it gets no egress and
      takes requests only from its evaluator. The evaluator is trusted code, on
      cores the engine doesn't use.
    - S3 events arrive at least once, so the scheduler treats each report key
      once, and it lists open tasks' prefixes after a restart to catch any it
      missed.
    - Kernel stages run the candidate in a pod with no network at all. Their
      report leaves through the pod's log, and the scheduler writes it to S3 at
      the same key, so every task completes the same way.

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
  participant Ref as Evaluator service
  Owner->>API: create campaign: model, goal, workload, hardware, engine, evaluator, budget
  API->>D: measure the pinned baseline on each target
  D-->>API: baseline and its noise bar
  API->>R: start sessions with the brief and your plugins
  loop until the budget is spent
    R->>API: read the notebook and the leaderboard
    R->>D: try ideas in the playground
    R->>API: submit an experiment: candidate and hypothesis
    API->>D: dispatch stage Jobs, cheapest first
    D-->>Ref: stage reports, through relay logs
    Ref->>API: verdict per target
    API-->>R: verdict and leaderboard update
  end
  Owner->>API: review verified wins
  API->>D: confirm on a second device, then promote
```

!!! note "Notice"

    - The goal and the evaluator, with its minimum effect and allowed accuracy
      drop, are registered before the first experiment, and an evaluator never
      changes, so a campaign can't move its own goalposts.
    - Researchers iterate freely in the playground. Only a submitted experiment
      counts, and the harness reruns it from scratch.

## What you bring, what the platform runs

A researcher is a coding agent you already use, with plugins you push. The
platform starts it on the right device, meters it, and judges what it submits.

![What you bring and what the platform runs. You bring a researcher spec, plugins, your own agent if you want one, and the budgets and goal. The scheduler starts the researcher pod, object storage mounts your plugins read-only, and the agent calls models through the metered gateway and submits experiments to the evaluators.](images/plugins.svg){ .arch-hero }

!!! note "Notice"

    - A plugin is a directory in the Claude Code plugin layout. Claude Code loads
      all of it. Codex loads its skills and local MCP servers, and the session
      records what it skipped.
    - Plugins run inside the researcher pod with its rights: the API and the
      gateway, nothing else. They can't extend a budget or read the evaluators.
    - Researcher pods run on GPU instances, so an agent can test its own
      change on a real device before it submits.
    - The agent runs inside [Strands Box](https://github.com/strands-agents/box),
      behind a flag while Box is in preview. Box checks each command, network
      request, and MCP tool call against a policy, and puts the session key into
      requests as they leave, so the agent never sees it. The flag stays off
      until Box is verified on x86-64 GPU nodes.
    - Every experiment records the plugin digests behind it, so the leaderboard
      can compare one set of skills against another.
    - The [plugin design](harness.md#plugins) holds the loading table and the rules.

## How researchers collaborate

Researchers share findings and build on each other's experiments. None of them
sees the evaluators' hidden inputs.

![How researchers collaborate. Researchers in one campaign read and write findings in a shared notebook, submit experiments that name their parents, and read verdicts from the leaderboard. The evaluators run experiments as stage Jobs with hidden tests, seeds, and references that never enter a researcher pod, and its verdicts feed the leaderboard.](images/collaboration.svg){ .arch-hero }

!!! note "Notice"

    - An experiment names the experiments it builds on, across researchers, so
      the lineage of every win is on record.
    - A researcher sees verdicts and report summaries, never the hidden tests or
      seeds that produced them.

## How the evaluators verify an optimization

Each experiment climbs a ladder of stages and stops at the first one it fails,
so most candidates die cheaply.

![The evaluators' stage ladder. Static, correctness, and micro are cheap filters that can only reject. Integration, e2e, attribution, and confirm are measured from outside the engine and are the only path to verified. Any stage can reject, and promotion comes later.](images/evaluator-ladder.svg){ .arch-hero }

!!! note "Notice"

    - Amber stages run the candidate's code in the process that takes the
      measurement, so a kernel could patch a timer or detect the test. They can
      stop a candidate early, but they can never accept one.
    - A kernel that is 3 times faster alone can move end-to-end throughput by a
      few percent. Attribution compares the gain the op's share of step time
      predicts with the gain the serving benchmark measures, and explains the
      gap.

See [The evaluators](harness.md#evaluators) for each stage's protocol.

## Scheduler and workers

The scheduler turns campaigns into tasks, and each task into a Kubernetes Job or
a JobSet. Each one runs one task, and its report in S3 completes it.

![Scheduler and workers. The scheduler reads tasks from DynamoDB, whose ids come from their inputs, and creates a JobSet in the campaign's Kueue LocalQueue. Kueue admits it through the team's ClusterQueue onto one pool's ResourceFlavor: dev, benchmark, or compile. Workers send heartbeats and lease renewals to the scheduler, and reports arrive as S3 events through SQS.](images/scheduler.svg){ .arch-hero }

!!! note "Notice"

    - A task's id comes from its inputs, so a crashed scheduler adopts the Jobs
      it already created instead of running them twice.
    - An engine stage is one JobSet: a model deployment and its evaluator,
      admitted together. Benchmarks get whole devices on tainted nodes, and the
      baseline runs interleaved with the candidate on the same device. Same-model devices
      differ by several percent, so nothing compares runs across nodes.
    - Kueue enforces each team's quota and shares idle capacity fairly.

See [Scheduler and workers](harness.md#scheduler) for leases, retries, budgets,
and preemption.

## Hardware targets

A target describes one kind of hardware: how to request it, which engine and
kernel languages it runs, and how to lock it down for a benchmark.

```mermaid
flowchart TB
  t["Target connector<br/>request, engine, kernels,<br/>benchmark lock-down"]:::cp
  t --> nv["NVIDIA on EC2 P5, P6, G6e<br/>nvidia.com/gpu<br/>vLLM · Triton, CUDA"]:::hw
  t --> trn["Trainium 2 on EC2 Trn2<br/>aws.amazon.com/neuron<br/>vllm-neuron · NKI"]:::hw
  t -.-> inf["Inferentia 2 on EC2 Inf2<br/>later"]:::later
  t -.-> other["Other clouds and on-premises<br/>later"]:::later
  classDef cp fill:#f3e8fd,stroke:#5b089b,color:#1f2328
  classDef hw fill:#fff8ec,stroke:#b26a00,color:#1f2328
  classDef later fill:#ffffff,stroke:#b26a00,color:#8c6d3f,stroke-dasharray:5 4
```

!!! note "Notice"

    - NVIDIA with vLLM ships first. Trainium 2 is designed in from the start
      and ships second.
    - One experiment can be verified on several targets, so a change tuned for
      one chip is checked on the others before it counts.

## Deployment on Kubernetes

Terraform creates the AWS side, and one Helm chart installs the control plane
on EKS.

![SwiftArena on AWS. People reach the API through an internal ALB. In one VPC with private subnets, Amazon EKS runs the swiftarena-system namespace with the API and UI, scheduler, evaluator service, and model gateway; Kueue and JobSet; and one namespace per team, on EC2 node pools that Karpenter manages. Amazon S3, DynamoDB, Amazon SQS, Amazon Bedrock, ECR, Secrets Manager, and KMS stay private to the VPC. People and machines log in through Amazon Cognito or your own OIDC provider.](images/deployment.svg){ .arch-hero }

!!! note "Notice"

    - Private by default. The ALB is internal, and it must list the CIDRs it
      admits. S3 blocks all public access and is reached through a VPC
      endpoint. Only control-plane roles reach DynamoDB, through its gateway
      endpoint, with deletion protection and point-in-time recovery on.
    - People log in through Amazon Cognito or your own OIDC provider. Worker
      pods prove who they are with pod-bound tokens. Control-plane components
      reach AWS through EKS Pod Identity, one least-privilege role each. Of
      the data-plane pods, only researchers, scoped to their own campaign's
      prefix and repository, and the staging task get a role.
    - No pod reaches the internet. The subnets have no NAT or internet gateway,
      and pods reach AWS only through VPC endpoints, whose policies allow only
      SwiftArena's bucket and table.

See [Deployment](harness.md#deployment) and [Security](harness.md#security).

## Every connector fills in the same template

Each connector family has one abstract base. The base owns the parts that must
never be skipped, and an integration writes only the hooks. See
[Connector families](design.md#connectors) in the design.

```mermaid
flowchart LR
  subgraph base["Family base: you never override these"]
    direction TB
    b1["Executor.launch<br/>render · read pod facts back · check pod classes · create"]
    b2["ArtifactStore.put / create / get<br/>hash · cap · create-only · digest check"]
  end
  subgraph hooks["Hooks: the only code an integration writes"]
    direction TB
    h1["_render · _pods · _create · _status · _read_log · _delete"]:::you
    h2["_put · _get · _head · _list"]:::you
  end
  b1 --> h1
  b2 --> h2
  hooks --> contract["family contract suite<br/>subclass it, pass it"]:::good
  contract --> reg["registry entry<br/>BUILTINS · optional extra"]
  classDef you fill:#e8f0fe,stroke:#1a73e8,color:#1f2328
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
```

!!! note "Notice"

    - The pod-class checks run on the rendered manifest, before anything is
      created, so an executor can't launch a candidate pod with egress, a token,
      or an AWS role.
    - A contract suite earns a registry entry. A new integration's test module
      subclasses its family's contract in `tests/contracts/` and supplies a
      `connector` fixture.
