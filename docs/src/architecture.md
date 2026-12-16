# Architecture

Fifteen sections, ordered from the outside in. Each one answers a single
question. Read the "Notice" box under each diagram. It points out the design
decision the picture shows. [Design](design.md) holds the interfaces and tables
behind each picture.

## Where SwiftArena fits in an RL gym

An agent acts in an environment and leaves behind trajectories. SwiftAnnotate,
the annotation component of SwiftArena, turns them into training signal and
checks that signal before the trainer uses it. The trainer consumes it and
updates the policy. SwiftAnnotate runs on the
SwiftArena core, which holds what every component shares: model backends,
sandboxes, inference infra, and component specs.

```mermaid
flowchart TB
  subgraph gym["RL gym"]
    direction LR
    policy["Policy model<br/>being trained"]
    env["Agent environment<br/>tools · code · browser"]
    policy -- actions --> env
    env -- observations --> policy
  end
  subgraph arena["SwiftArena"]
    direction TB
    sa["<b>SwiftAnnotate</b><br/>rewards · trust checks · provenance"]:::hero
    core["<b>Core</b><br/>backends · sandboxes · inference infra · specs"]
    sa -- uses --> core
  end
  env == "recorded trajectories" ==> sa
  sa == "labeled dataset" ==> trainer["Trainer<br/>TRL · verl · verifiers"]
  sa -. "R.2: online reward fn" .-> trainer
  trainer -- "new weights" --> policy
  classDef hero fill:#3b6fd8,color:#fff,stroke:#2a56b0,stroke-width:2px
```

!!! note "Notice"

    - SwiftArena never trains or runs environments. It produces rewards and
      checks them, so it works with any trainer.
    - Offline first (solid arrows). The dotted online path (R.2) reuses the
      same components, and records every reward the trainer receives.

## How a judge earns trust

A judge is measured before a trainer may use it, and every measurement is tied
to the judge's fingerprint. See [Reward trust](design.md#reward-trust) in the
design.

```mermaid
flowchart LR
  judge["<b>Judge</b><br/>fingerprint f"]:::hero
  gold[("gold set<br/>human labels")]
  judge --> cal["<b>calibrate</b> · R.3<br/>kappa · correlation · intervals"]
  gold --> cal
  judge --> exp["<b>exploit_report</b> · R.4<br/>padding · injection · refusal"]
  judge --> rep["<b>replay_check</b> · R.5<br/>flips on a resample"]
  cal & exp & rep --> reports[("reports for f")]
  reports --> policy{"<b>TrustPolicy</b> · R.7<br/>clears the bar?"}
  policy -- yes --> fn["<b>as_reward_fn</b> · R.2"]
  policy -- no --> stop["refuses to start,<br/>names the metric"]:::bad
  fn --> trainer["Trainer"]
  fn --> store[("every reward<br/>on record")]
  store --> diff["<b>diff_runs</b> · R.5<br/>what changed, which items moved"]
  classDef hero fill:#3b6fd8,color:#fff,stroke:#2a56b0,stroke-width:2px
  classDef bad fill:#fdecea,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - A report vouches for one fingerprint. Change the judge's model, prompt, or
      version, and it has to earn trust again.
    - The checks are cheap next to a training run. A judge that rewards padding
      is caught on a few hundred items, not after a policy has learned it.

## The layers, top to bottom

Each box depends only on boxes below it. SwiftAnnotate sits on top of the core.
Read it top-down, as one dataset run moving through the system.
See [Packages and the dependency rule](design.md#packages-and-the-dependency-rule)
and [Architecture](design.md#architecture) in the design.

```mermaid
flowchart TB
  subgraph annotate["SwiftAnnotate · swiftarena.annotate"]
    run["<b>label_dataset</b><br/>streaming · concurrency · resume"]
    dir[("run directory<br/>labeler.json · records.jsonl")]
    labeler["<b>Labeler</b><br/>annotate → validate → retry"]
    ann["<b>Annotator</b><br/>owns the prompt and label type"]
    val["<b>Validator</b><br/>score 0–1 with reasoning"]
  end
  subgraph core["Core · swiftarena"]
    items[("item source<br/>text · agent trajectories<br/>later: images · audio · video")]
    be["<b>Backend</b><br/>structured output · retries"]
    ll["LiteLLMBackend<br/>one LiteLLM model string per provider"]
  end
  run -- reads --> items
  run -- writes --> dir
  run --> labeler
  labeler --> ann & val
  ann --> be
  val --> be
  be --> ll
  ll --> hosted["hosted APIs<br/>OpenAI · Anthropic · Gemini · Groq · Bedrock · …"]
  ll --> selfhosted["self-hosted<br/>vLLM · SGLang · Ollama"]
  selfhosted -.- infra["infra/<br/>we operate these"]:::ops
  classDef main fill:#eef3fc,stroke:#3b6fd8,color:#1f2328
  classDef ops fill:#fff4e5,stroke:#d9822b,color:#1f2328
  class run,labeler,ann,val,be main
```

!!! note "Notice"

    - Every arrow from SwiftAnnotate points into the core, and none points back.
      `tests/test_layering.py` fails when a core module imports
      `swiftarena.annotate`.
    - Only `label_dataset` knows about files. The `Labeler` handles one item, so
      it can later serve as an online reward function.
    - Only backends know about providers. Annotators and validators never see an
      HTTP client.

## Code judges and model judges

Two roles crossed with two kinds of execution. Green means code: deterministic,
free, and exact. Purple means a model: non-deterministic, costs tokens, and
handles judgment calls. Rewards should come from green whenever they can.
See [Annotation and judges](design.md#annotation-and-judges) in the design.

<div class="judge-matrix">
  <div></div>
  <div class="judge-head judge-code">Code · deterministic</div>
  <div class="judge-head judge-model">Model · non-deterministic</div>
  <div class="judge-role">Produce a label<small>Annotator · a judge when the label is a Score</small></div>
  <div class="judge-cell judge-code"><ul><li>exact or normalized answer match</li><li>regex answer extraction</li><li>JSON schema validity</li><li>instruction constraints: length, keywords, format</li><li>packs: math equivalence, tests pass, Lean proof</li></ul></div>
  <div class="judge-cell judge-model"><ul><li>rubric judge for a response or trajectory</li><li>text classifier</li><li>pairwise preference (Phase 2)</li></ul></div>
  <div class="judge-role">Check a label<small>Validator</small></div>
  <div class="judge-cell judge-code"><ul><li>score in range</li><li>cited span or step exists</li><li>label format</li></ul></div>
  <div class="judge-cell judge-model"><ul><li>is the judge's reason grounded in the response?</li><li>does the label fit the text?</li></ul></div>
</div>

|  | Code judge | Model judge |
|---|---|---|
| Same item, same output | yes, guaranteed by contract | no, not even at temperature 0 |
| Cost per item | CPU time, zero tokens | tokens and latency |
| Do retries help? | no, so with a validator the Labeler refuses `max_attempts > 1` | yes, with the critique as feedback |
| Variance control | none needed | `Vote(judge, samples=n)` |
| Fingerprint changes when | you bump its `version` | instructions, model, params, or task `version` change (timeout and retry do not) |
| Runs on | thread or process pool, sandbox for agent code | the event loop, waiting on HTTP |

### Composing a reward for a coding task

Every combinator is itself a judge, so they nest. The expensive model judge only
runs when the cheap check passes.
See [Composing judges](design.md#composing-judges-phase-1) in the design.

```mermaid
flowchart LR
  traj[("coding<br/>trajectory")] --> builds
  subgraph gate["Gate · pass_at = 1.0"]
    direction LR
    builds["builds<br/>CodeJudge · sandbox"]:::code
    subgraph weighted["Weighted"]
      direction TB
      tests["tests_pass · weight 0.7<br/>CodeJudge · sandbox"]:::code
      vote["Vote · 3 samples · median<br/>weight 0.3"]:::model
      rubric["RubricJudge<br/>LLM"]:::model
      vote --> rubric
    end
    builds -- "passes" --> weighted
  end
  builds -- "fails" --> zero["Score 0<br/>no model cost"]:::bad
  weighted --> score["Score<br/>value · reason<br/>breakdown: builds · tests · rubric"]:::good
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
  classDef model fill:#ede7f6,stroke:#5e35b1,color:#241a3a
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

### Falling back when code can't decide

For math, an exact check is best. When the answer can't be parsed, the code
judge raises `Undecidable` and a model checks equivalence instead.

```mermaid
flowchart LR
  item[("math answer")] --> exact
  subgraph fb["Fallback"]
    direction LR
    exact["exact_match<br/>CodeJudge"]:::code
    equiv["equivalence judge<br/>LLM"]:::model
    exact -. "raises Undecidable<br/>answer could not be parsed" .-> equiv
  end
  exact -- "decided" --> s1["Score"]:::good
  equiv --> s2["Score"]:::good
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
  classDef model fill:#ede7f6,stroke:#5e35b1,color:#241a3a
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
```

### Where each kind runs

Model calls wait on the network. Code judges burn CPU. They run in different
places so neither stalls the other.

```mermaid
flowchart LR
  runner["label_dataset<br/>items in flight capped by concurrency"] --> llm
  runner --> code
  subgraph loop["asyncio event loop"]
    llm["model judges and validators<br/>awaiting HTTP"]:::model
  end
  subgraph pool["thread or process pool"]
    code["code judges<br/>run_in = thread or process"]:::code
  end
  subgraph sandbox["Sandbox · DockerSandbox"]
    exec["agent-written code<br/>no network · read-only root<br/>CPU, memory, time limits"]:::code
  end
  code -- "executes untrusted code" --> exec
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
  classDef model fill:#ede7f6,stroke:#5e35b1,color:#241a3a
```

!!! note "Notice"

    - `deterministic` is part of the interface. The library uses it to refuse
      configurations that can't help, such as retrying a code judge or voting over
      it.
    - `Score.breakdown` keeps every sub-score in the record. When the rubric loves
      a trajectory whose tests fail, the disagreement shows up there. That is the
      raw material for detecting reward hacking.
    - Agent-written code never runs in our process. It runs in a sandbox with no
      network.

## Lean: the strongest reward there is

A proof that the Lean kernel accepts is exactly right, and no model is involved.
Lean judges are code judges (green), so they inherit the determinism contract,
composition, and the sandbox. Speed and trust pull apart, so there are two
tiers.
See [Lean formal verification](design.md#lean-formal-verification) in the design.

```mermaid
flowchart LR
  att[("LeanAttempt<br/>statement + proof")] --> fast
  subgraph sandbox["sandbox lane · no network · read-only root · memory limits"]
    direction LR
    subgraph gate["lean_reward = Gate"]
      direction LR
      fast["<b>lean_compiles</b><br/>fast tier · warm REPL pool<br/>errors · sorries · goal states"]:::code
      trusted["<b>lean_proves</b><br/>trusted tier · lake comparator<br/>exact statement · axiom allowlist<br/>kernel replay"]:::code
      fast -- "compiles<br/>no sorry" --> trusted
    end
  end
  fast -- "error or sorry" --> zero["Score 0<br/>reason: first error"]:::bad
  trusted -- "proved" --> one["Score 1"]:::good
  trusted -- "mismatch or<br/>forbidden axiom" --> zero2["Score 0<br/>reason: what failed"]:::bad
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

### Every known exploit is a test fixture

Provers under RL pressure find loopholes. Each loophole is a fixture that must
get the right verdict before a release ships. The exploit table in
[Lean formal verification](design.md#lean-formal-verification)
lists each one and the tier that catches it.

### Proof repair is the Labeler loop, unchanged

Put an LLM prover in the annotator slot and Lean in the validator slot. The
critique-feedback loop becomes a proof-repair loop. Accepted proofs are verified
training data.

```mermaid
flowchart LR
  prob[("LeanProblem<br/>formal statement")] --> prover["LLM prover<br/>LLMAnnotator"]:::model
  prover -- "candidate proof" --> val["LeanValidator<br/>fast tier"]:::code
  val -- "critique: error at tactic 4<br/>goal ⊢ n + 0 = n" --> prover
  val -- "compiles" --> trusted["lean_proves<br/>trusted tier"]:::code
  trusted --> data[("verified proofs<br/>prover training data")]:::good
  val -- "max_attempts used up" --> rej["Rejected record<br/>with every attempt"]:::meh
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
  classDef model fill:#ede7f6,stroke:#5e35b1,color:#241a3a
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef meh fill:#fff4e5,stroke:#d9822b,color:#1f2328
```

### Lean infra

The same pattern as the model infra. One YAML file pins each Lean environment,
and everything else is generated from it.

```mermaid
flowchart LR
  yaml[("infra/lean/projects.yaml<br/>toolchain · Mathlib rev<br/>heartbeats · allowed axioms")] --> render["render.py"]
  render --> image["pinned image<br/>Lean v4.36 · Mathlib cache<br/>REPL · comparator deps"]
  image --> pool["warm REPL pool<br/>imports Mathlib once<br/>recycled after N checks"]
  image --> gymtool["the gym's Lean tool<br/>same image as the judge"]
  pool -- "stdin and stdout<br/>no network listener" --> judges["Lean judges"]:::code
  judges --> bench["bench: proofs per second<br/>at pool size 1, 4, 8"]
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
```

!!! note "Notice"

    - The final reward always comes from the trusted tier. The fast tier only
      filters cheaply and gives feedback.
    - The Lean version is in the fingerprint. Bumping Mathlib starts a new run, so
      verdicts from two Lean versions never mix.
    - The agent's Lean tool and the judge use the same image, so a proof can't
      work in the environment and then fail in the judge.
    - The REPL pool talks over stdin and stdout inside containers. There is no
      network listener to secure.

## One item's life, as a state machine

Every item ends in exactly one of four states. These four states are the four
record types written to disk.
See [Labeler](design.md#labeler) in the design.

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Annotate
  Annotate --> Unvalidated: no validator
  Annotate --> Validate: label
  Validate --> Accepted: score at or above threshold
  Validate --> Annotate: below threshold, attempts left, critique becomes feedback
  Validate --> Rejected: below threshold, no attempts left
  Annotate --> Failed: ItemError
  Validate --> Failed: ItemError
  Accepted --> [*]
  Rejected --> [*]
  Unvalidated --> [*]
  Failed --> [*]
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
  classDef meh fill:#fff4e5,stroke:#d9822b,color:#1f2328
  class Accepted good
  class Failed bad
  class Rejected,Unvalidated meh
```

!!! note "Notice"

    - The loop back to Annotate carries the validator's critique. v0.1 retried
      blindly, without it.
    - `Failed` is the only state that a resume retries.

## A retry with feedback, call by call

Classifying a support ticket's intent, where the first label gets rejected.
Follow the numbers.
See [LLM base classes](design.md#llm-base-classes) in the design.

```mermaid
sequenceDiagram
  autonumber
  participant L as Labeler
  participant A as IntentClassifier
  participant V as IntentValidator
  participant B as Backend
  participant M as Model API
  L->>A: annotate(ticket)
  A->>B: complete([system, user: ticket text], Intent)
  B->>M: chat completion, strict JSON schema
  M-->>B: intent = "billing"
  B-->>A: Output(Intent, usage)
  A-->>L: Intent
  L->>V: validate(ticket, intent)
  V->>B: complete([system, user: ticket + intent], Score)
  B-->>V: Score 0.3, "asks to cancel, not about a charge"
  V-->>L: Score 0.3 is below threshold 0.5
  Note over L: attempt 2 with Feedback(previous, critique)
  L->>A: annotate(ticket, feedback)
  A->>B: [system, user: ticket, assistant: previous intent, user: critique]
  B-->>A: intent = "cancellation"
  L->>V: validate(ticket, intent)
  V-->>L: Score 0.9 → Accepted record
```

!!! note "Notice"

    - Step 12 is the key one. The previous answer goes back as an assistant turn
      and the critique as a user turn. The base class does this, so no task
      re-implements it.
    - Usage from all four model calls is summed into the one record.

## Two retry loops with two different jobs

There are two kinds of retry. The inner loop fixes unreliable calls. The outer
loop fixes wrong answers.
See [Backends](design.md#backends) and [Errors](design.md#errors) in the design.

```mermaid
flowchart LR
  subgraph outer["Outer loop · Labeler · fixes wrong answers"]
    direction TB
    a1["annotate"] --> v1["validate"]
    v1 -- "score too low:<br/>critique becomes feedback" --> a1
  end
  subgraph inner["Inner loop · Backend · fixes flaky calls"]
    direction TB
    provider["provider call"] --> ok{"result"}
    ok -- "retryable" --> wait["backoff + jitter<br/>429 · 5xx · timeout · bad JSON"]
    wait --> provider
  end
  outer -- "every model call" --> inner
  ok -- "valid output" --> back["value goes back<br/>to the outer loop"]:::good
  ok -- "not retryable<br/>or attempts used up" --> fail["item becomes Failed<br/>401 · 400 · …"]:::bad
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - Each loop has one owner. The SDK's own retries are turned off, so a 429 is
      never retried in two places.
    - Whether an error is retryable is a property of the error type (`retryable`),
      not an if-chain.

## The main types

Data shape first. Everything else is functions over these types. Inputs first,
then outputs. The inputs are core types in `swiftarena.types`. The outputs,
apart from the core `Output`, belong to SwiftAnnotate.
See [Types](design.md#types) in the design.

```mermaid
classDiagram
  direction TB
  class Item {
    +id: str
  }
  class PromptResponse {
    +prompt: list~Message~
    +response: str
    +reference: str
  }
  class Trajectory {
    +task: TaskSpec
    +messages: list~Message~
    +outcome: Outcome
  }
  class Message {
    +role
    +content: str or parts
  }
  Item <|-- PromptResponse
  Item <|-- Trajectory
  Trajectory o-- Message
  Message o-- TextPart
  Message o-- ImagePart
  note for ImagePart "M.1, later modalities add parts"
  note for Trajectory "Phase 1"
```

```mermaid
classDiagram
  direction TB
  class Output~T~ {
    +value: T
    +usage: Usage
  }
  class Score {
    +value: 0..1
    +reason: str
    +breakdown: dict
  }
  class Feedback~L~ {
    +previous: L
    +critique: str
  }
  class LabelRecord {
    <<union on status>>
    +item_id
    +usage
  }
  class Accepted {
    +label
    +validation: Score
    +previous_attempts
  }
  class Rejected {
    +label
    +validation: Score
    +previous_attempts
  }
  class Unvalidated {
    +label
  }
  class Failed {
    +error
    +previous_attempts
  }
  LabelRecord <|-- Accepted
  LabelRecord <|-- Rejected
  LabelRecord <|-- Unvalidated
  LabelRecord <|-- Failed
```

!!! note "Notice"

    - `LabelRecord` is a union. A `Failed` record has no label field, so "failed
      but has a label" cannot be represented.
    - `Message` is used both for prompts and, in Phase 1, for agent transcripts.
      There is one conversation model.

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

## Crash, rerun, converge

Run the same command after a crash and it picks up where it stopped. Every
decision is derived from what is on disk.
See [Dataset runs](design.md#dataset-runs) in the design.

```mermaid
flowchart TD
  start(["label_dataset(labeler, items, RunDirectory(path))"]) --> claim["claim labeler.json<br/>temp file + hard link, created only if absent<br/>racing runs agree on one owner"]
  claim --> same{"stored fingerprint = ours?<br/>runtime settings excluded"}
  same -- no --> conflict["ResumeConflictError<br/>nothing was touched"]:::bad
  same -- yes --> repair["truncate a partial last line"]
  repair --> load["read records.jsonl<br/>done = ids whose latest record is not Failed,<br/>or failed deterministically on the same input"]
  load --> next{"next item"}
  next -- "already done or duplicate" --> skip["skip"] --> next
  next -- new --> slot["wait for a free slot<br/>at most 'concurrency' in flight"]
  slot --> label["Labeler.label(item)<br/>append record, then a sync<br/>shared by the items that finish together"] --> next
  next -- "no more items" --> summary(["RunSummary"])
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - The fingerprint check stops you from mixing labels from two configurations
      in one dataset. It covers instructions, models, params, and each task's
      `version`, but not the Python code inside `build_prompt`, so bump the
      version when you change that. Runtime settings such as timeout and retry are
      left out, so tuning them never blocks a resume.
    - Memory stays flat. The producer waits for a free slot before it starts the
      next item.

## What adding a task costs

At the top, the two ways to write a task: a model-backed class or a plain
function. Below each, what it inherits.
See [LLM base classes](design.md#llm-base-classes) and [Code judges](design.md#code-judges) in the design.

```mermaid
flowchart TB
  task["<b>You write one small class</b><br/>class TextClassifier(LLMAnnotator)<br/>label_type = Classification<br/>version = '1'<br/>default_instructions = '…'<br/>build_prompt(item)"]:::you
  task --> f1["retry dialog<br/>with feedback"] & f2["validation and<br/>thresholds"] & f3["every<br/>provider"] & f4["retries and<br/>concurrency"] & f5["resume and<br/>provenance"]
  code["<b>Or a plain function</b><br/>@code_judge(version='1')<br/>def exact_match(item) -> Score"]:::codejudge
  code --> f2 & f3x & f4 & f5
  f3x["deterministic contract<br/>checked for you"]
  classDef you fill:#3b6fd8,color:#fff,stroke:#2a56b0
  classDef codejudge fill:#e0f2f1,stroke:#00796b,color:#12312e
```

!!! note "Notice"

    - Annotators are protocols. A code judge or a combinator is just another
      annotator, with no base class required.
    - A code check on a label is a validator, so every rejection takes the same
      retry path.

## Every connector fills in the same template

Five families of connectors. Each family has one abstract base. The base owns
the parts that must never be skipped, and an integration writes only the hooks.
Four bases live in the core. `RecordStore` lives in SwiftAnnotate, because a
store holds label records.
See [Connectors](design.md#connectors) in the design, and the
[connector guide](connectors.md) for a skeleton of each family.

```mermaid
flowchart LR
  subgraph base["Family base: you never override these"]
    direction TB
    b1["Backend.complete<br/>retry · parse · usage"]
    b2["ItemSource.__aiter__<br/>validate · name the location"]
    b3["RecordStore.open<br/>claim · fingerprint check · conflict<br/>then open"]
    b4["Sandbox.run / session<br/>pinned image · limits · timeout · teardown"]
    b5["DeployTarget.deploy<br/>render · apply · security gates"]
  end
  subgraph hooks["Hooks: the only code an integration writes"]
    direction TB
    h1["_complete"]:::you
    h2["_rows"]:::you
    h3["_claim · _records · _append<br/>optional _open · _close"]:::you
    h4["_create · _write · _exec · _destroy"]:::you
    h5["_render · _apply · _endpoint · _destroy"]:::you
  end
  b1 --> h1
  b2 --> h2
  b3 --> h3
  b4 --> h4
  b5 --> h5
  hooks --> contract["family contract suite<br/>subclass it, pass it"]:::good
  contract --> reg["registry entry<br/>BUILTINS · optional extra"]
  classDef you fill:#e8f0fe,stroke:#1a73e8,color:#1f2328
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
```

!!! note "Notice"

    - Retries, error mapping, the fingerprint check, and the security gates live
      once, in the base. A new integration cannot forget them.
    - A contract suite earns a registry entry. A new integration's test module
      subclasses its family's contract and supplies a `connector` fixture. The
      fixture returns a factory, so the suite can open a store twice or race two
      opens.

```mermaid
flowchart TB
  judge["tests_pass · Lean REPL pool<br/>any judge that runs untrusted code"] --> sb["Sandbox<br/>run(Job) → JobResult<br/>session(image, limits)"]
  sb --> docker["DockerSandbox<br/>local socket or ssh:// host<br/>--network none · read-only root"]
  sb --> modal["ModalSandbox<br/>block_network"]
  sb --> fargate["FargateSandbox<br/>fresh microVM per task · one command<br/>AWS endpoints only · no task role"]
  sb --> runpod["RunPodSandbox<br/>ships only if the egress probe fails to connect"]:::maybe
  docker & modal & fargate & runpod --> probe["contract suite<br/>egress probe · limits · fresh per session"]:::good
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef maybe fill:#f1f1f1,stroke:#999,color:#444,stroke-dasharray:4 3
```

!!! note "Notice"

    - There is no switch that turns networking on. Each sandbox proves its
      isolation with an egress probe in its contract suite. If the probe can
      connect, that implementation doesn't ship.
    - AWS runs jobs on Fargate, not Lambda. Lambda reuses execution environments
      between invocations, so one job's code could persist into the next.

## Our open-source inference infra

One YAML file describes every model we serve. Each deploy target renders its own
files from it and passes the same three gates.
See [Inference infra](design.md#inference-infra) in the design.

```mermaid
flowchart TB
  yaml[("infra/models.yaml<br/>model · engine · GPU · context · tokenizer · bench baseline")] --> dt["DeployTarget.deploy(model)<br/>render → apply → gates"]
  dt --> compose["ComposeTarget<br/>vLLM on GPU · Ollama on CPU/Mac<br/>127.0.0.1 only"]
  dt --> aws["AwsTarget<br/>EC2 GPU · private subnet · no public IP<br/>reached by SSM port forward"]
  dt --> modal["ModalTarget<br/>vLLM on Modal GPUs<br/>proxy auth required"]
  compose & aws & modal --> gates{"three gates"}
  gates --> c1["anonymous request refused<br/>or keyless on loopback"] & c2["keyed structured call<br/>reports output tokens"] & c3["GuideLLM bench<br/>meets baseline"]
  gates -- "any gate fails" --> down["teardown"]:::bad
  c1 & c2 & c3 --> prov(["Endpoint → LiteLLMBackend"]):::good
  classDef good fill:#e6f4ea,stroke:#2e7d32,color:#1f2328
  classDef bad fill:#fde7e9,stroke:#c62828,color:#1f2328
```

!!! note "Notice"

    - Private by default. Compose publishes ports on `127.0.0.1` only. AWS has no
      public IP and no inbound rules, and is reached through an SSM port forward.
      Modal requires proxy auth. vLLM requires its API key. Ollama has no key
      auth, so its anonymous gate requires a loopback address instead.
    - The gates are part of the `DeployTarget` template. A deploy that fails one
      is torn down, so nothing is left half verified.

## Build order

Each box is one PR with its own checks. Tracks below the foundation can be built
in parallel.
See the [Roadmap](roadmap.md) for each PR's checks.

```mermaid
flowchart TB
  subgraph phase0["Phase 0 · foundation"]
    direction LR
    p01["0.1 scaffold"] --> p02["0.2 core types"]
    p02 --> p03["0.3 OpenAIBackend<br/>replaced by N.1"]
    p02 --> p04["0.4 Labeler"]
    p04 --> p05["0.5 runner"]
    p03 --> p06["0.6 text tasks"]
    p05 --> p06
    p06 --> p07["0.7 connector families"]
    p07 --> p08["0.8 docs"]
  end
  subgraph track["Infra and provider track"]
    direction LR
    i1["I.1 DeployTarget + Compose"]:::ops --> i2["I.2 contract suite"]:::ops
    i2 --> n1["N.1 LiteLLMBackend"]:::ops
    i2 --> i3["I.3 AWS"]:::blocked
    i2 --> i4["I.4 Modal"]:::blocked
  end
  subgraph sbtrack["Sandbox track"]
    direction LR
    s1["S.1 base + Docker"]:::ops --> s2["S.2 Modal"]:::ops
    s1 --> s3["S.3 AWS Fargate"]:::ops
    s1 --> s4["S.4 RunPod"]:::blocked
  end
  subgraph rtrack["Reward trust track · Phase 1"]
    direction LR
    r1["R.1 combinators"]:::trust --> r2["R.2 trainer adapters"]:::trust
    r1 --> r3["R.3 calibration"]:::trust --> r4["R.4 exploits"]:::trust
    r2 --> r5["R.5 provenance"]:::trust
    r2 & r4 --> r7["R.7 trust policy"]:::trust
    r1 --> r6["R.6 trajectories"]:::trust
  end
  subgraph leantrack["Lean track"]
    direction LR
    l1["L.1 fast tier"]:::code
    l1 --> l2["L.2 trusted tier"]:::code
    l2 --> l3["L.3 Lean tasks"]:::code
    l1 --> l4["L.4 tactic labels"]:::code
  end
  p07 ==> i1
  p07 ==> s1
  s1 ==> l1
  s1 ==> r1
  classDef trust fill:#eef3fc,stroke:#3b6fd8,color:#1f2328
  classDef ops fill:#fff4e5,stroke:#d9822b,color:#1f2328
  classDef blocked fill:#f1f1f1,stroke:#999,color:#666,stroke-dasharray:4 3
  classDef code fill:#e0f2f1,stroke:#00796b,color:#12312e
```

!!! note "Notice"

    - 0.1 to 0.8, S.1 to S.3, I.1, I.2, and N.1 are built. The reward trust
      track is next, because it is what SwiftArena offers that other tools don't.
    - Grey boxes are deferred. They widen infra the ecosystem already covers.
    - `LiteLLMBackend` came after the contract suite, so it is proven the same
      way as everything else.

