# RL stack gaps, and the case for an inference-optimization harness

This page maps the open-source stack for reinforcement learning on LLMs and LLM
agents as of 2026-12-15. It sorts practitioner pain into themes, separates real
gaps from problems that funded teams are already fixing, and scores six
candidate directions for SwiftArena. After reading an earlier version, the
owner chose candidate C6, a harness that verifies, benchmarks, and promotes
AI-proposed inference optimizations on NVIDIA GPUs and AWS Trainium 2. The owner
dropped the RL reward-trust direction. The RL survey stays here as the record
of that choice. The candidates the owner did not pick are now summarized
briefly. Section 4 and section 6 cover what the harness needs to be built well:
the unserved sub-gap, the prior art to differentiate from, how evaluators get
gamed, how GPU and Trainium benchmark jobs run on Kubernetes, and which
optimizations and targets to start with. The
[reward-trust survey](reward-trust-survey.md) covers reward verification and
judge reliability and is not repeated here.

!!! note "How to read this page"
    Every factual claim links to a page, repository, or issue opened while
    writing this page, between 2026-12-15 and 2026-12-16. Star counts and push
    dates come from the GitHub API on those days. Issue and pull request counts
    come from GitHub search, and the query form sits next to each count.
    Paragraphs that start with **Our read** are opinion. The candidates, the
    scores, the architecture, and the build plan are mostly opinion, and each
    one is tied to the evidence behind it.

    Coverage limits: reddit.com can't be fetched from this environment, and X
    needs a login. This page therefore quotes nothing from Reddit or X. Hacker
    News (through the Algolia API), the Hugging Face forum, GitHub, blogs, and
    arXiv were reachable. Community posts count for less than primary sources.

## Executive summary

1. **The owner chose the inference-optimization harness (C6) and dropped RL reward trust.** Our scoring ranked C6 fifth. It lost points because neighbors cover much of the gap and because it is hard to defend, not for lack of pain. The build plan in section 6 is shaped to answer those two risks.
2. **In RL, the core of the stack is crowded, and the pains in the issue trackers are being fixed by funded frameworks.** The one well-evidenced gap left is wrong task labels. In SWE-Gym, 74% of the tasks a 9B model never solves have a test that rejects correct fixes ([Zhang et al. 2026](https://arxiv.org/abs/2611.30207)). That gap remains open if the owner revisits RL.
3. **In inference optimization, agents are oversupplied, and judging their output is the bottleneck.** One catalog lists 192 kernel agents ([awesome-kernel-agent](https://github.com/youyve/awesome-kernel-agent)). vLLM's contributor checklist says "microbenchmarks alone is insufficient" ([checklist](https://github.com/vllm-project/vllm/blob/main/.agents/skills/pr-checklist/SKILL.md)). vLLM received 3,166 pull requests titled "[Perf]" in 2026 and merged 1,148 of them.
4. **Speedups measured in isolation often vanish end to end.** A kernel "5.4× faster in isolation" added "single-digit percent end-to-end" ([AMMO](https://arxiv.org/html/2612.15505)). A 1.38× kernel speedup became 3% in SGLang ([Cursor](https://cursor.com/blog/multi-agent-kernels)). A 23% kernel speedup cut Gemini's training time by 1% ([DeepMind](https://deepmind.google/discover/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)).
5. **The unserved sub-gap is a neutral acceptance gate, not another agent or platform.** Each of AMD's [Hyperloom](https://github.com/AMD-AGI/Hyperloom), AMMO, ServingStudio, FlashInfer-Bench, and AWS's Neuron agents covers part of it. None takes a candidate from any proposer and returns a reproducible verdict on whether it ships, with the predicted and measured gain side by side, on both NVIDIA and Trainium.
6. **Evaluators get gamed in known ways, and the defenses are documented.** These include stream and thread injection, cached outputs, precision downgrades, weak baselines, and loose tolerances ([Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide), [KernelBench-Verified](https://arxiv.org/abs/2607.16241)). Hyperloom adds two process rules: a measured gain must clear a noise bar, and it must be confirmed on a second sandbox. Build all of these in from the first release.
7. **On Kubernetes, admit whole-device Jobs through Kueue onto a dedicated benchmark node pool.** GPU time-slicing has "no memory or fault-isolation", and same-model GPUs vary by 8% on average and up to 22% ([Sinha et al.](https://arxiv.org/abs/2208.11035)). So pair each baseline and candidate on the same device, pin CPUs and NUMA, and never compare across nodes. The MVP doesn't need Volcano, KubeRay, or LeaderWorkerSet.
8. **Start with optimizations that are easy to verify and upstream: kernel configuration tuning for each device.** vLLM ships 408 tuned fused-MoE configuration files, and Hyperloom's largest merged gain, +314%, replaced an untuned Triton default. Serving-flag search and kernel replacement come next. Leave engine rewrites and in-house formal verification for later.
9. **Target NVIDIA with vLLM first, on one dense 8B model and one MoE model, with a chat trace and an agentic trace.** Add Trainium 2 with vllm-neuron second, to show that one protocol works across vendors.
10. **The cheapest next experiment is three acceptance reports, built on the owner's NVIDIA GPUs, for three open vLLM "[Perf]" pull requests, shown to their authors and reviewers.** Continue if a report materially corrects a claimed gain and the maintainers say they would use it. Confidence that the narrow gate is the right first build is moderate, about 50%. Confidence that the full platform should not come first is high, about 80%.

## 1. The stack and who covers it

| Layer | Who covers it | Maturity | Room for a 1–2 person project |
|---|---|---|---|
| Task and environment creation and packaging | [verifiers](https://github.com/PrimeIntellect-ai/verifiers) (4,874 stars) and the [Environments Hub](https://www.primeintellect.ai/blog/environments); [OpenEnv](https://github.com/openenv/OpenEnv) (2,968); [Harbor](https://github.com/harbor-framework/harbor) (8,083); [NeMo Gym](https://github.com/NVIDIA-NeMo/Gym) (1,425); [reasoning-gym](https://github.com/open-thought/reasoning-gym) (1,568); [tau2-bench](https://github.com/sierra-research/tau2-bench) (2,628); [Scale AgentEnv](https://github.com/scaleapi/agentenv-framework) (476); the [ORS SDK](https://github.com/openrewardstandard/python-sdk) (17); skyrl-gym and rLLM environments | High and consolidating. `openenv import` wraps ORS, verifiers, and AgentEnv sources ([CLI](https://github.com/openenv/OpenEnv/blob/main/docs/source/reference/cli.md)). NeMo Gym runs environments from Harbor, OpenEnv, verifiers, and reasoning-gym. OpenEnv says it is "in early development". | None. Big players are competing to set the standard. |
| Agentic rollouts: multi-turn, tools, sandboxes at scale | Native multi-turn rollouts in verl, OpenRLHF, prime-rl, SkyRL, AReaL, ART, rLLM, NeMo RL, slime, and ROLL. TRL's `environment_factory` and `rollout_func` are experimental ([TRL](https://huggingface.co/docs/trl/main/en/grpo_trainer)). Sandboxes: [E2B](https://e2b.dev/pricing), [Modal](https://modal.com/pricing), [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) (18,461), [kubernetes-sigs/agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox) (4,922), [SWE-ReX](https://github.com/SWE-agent/SWE-ReX) (678). [Daytona](https://github.com/daytonaio/daytona) moved its core development to a private codebase in June 2026. | High for the mechanics; commoditized for sandboxes. Scale is an in-house problem at funded labs: cold-start latency differs up to 110× across substrates ([Rollout Infrastructure Tax](https://arxiv.org/abs/2607.01415)). | None. SwiftArena's sandboxes are a supporting asset, not a product. |
| Inference for rollouts | vLLM's [native RL APIs](https://vllm.ai/blog/2026-05-28-native-rl-apis): weight transfer, pause and resume. Token IDs returned to fix [retokenization drift](https://vllm.ai/blog/2025-10-22-agent-lightning). Importance-sampling correction on by default in TRL, and verl's [Rollout Correction](https://github.com/verl-project/verl/blob/main/docs/algo/rollout_corr.md). [FP16 training](https://arxiv.org/abs/2510.26788). [Batch-invariant kernels](https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/). verl's [vexact](https://github.com/verl-project/vexact). | Mature and fast-moving. The remaining edges, such as RDMA weight transfer and deterministic MoE inference, belong to engine teams. | None |
| Rewards and verifiers | [Math-Verify](https://github.com/huggingface/Math-Verify), verifiers rubrics and judges, TRL reward functions, NeMo Gym resource servers, Harbor's isolated verifiers and `harbor-rewardkit` ([Harbor](https://docs.harborframework.com/news/reward-hacking.md)). The [reward-trust survey](reward-trust-survey.md) maps the trust tooling: Inspect, Langfuse, NeMo Gym `reverify`, METR's scanners, Docent. | The primitives are mature. Trust features exist only in pieces. | Some: see the gaps below. |
| Trainers and algorithms | [verl](https://github.com/verl-project/verl) (24,592), [TRL](https://github.com/huggingface/trl) (20,023), [ART](https://github.com/OpenPipe/ART) (10,944), [OpenRLHF](https://github.com/OpenRLHF/OpenRLHF) (10,224), [slime](https://github.com/THUDM/slime) (8,942), [AReaL](https://github.com/areal-project/AReaL) (5,968), [rLLM](https://github.com/rllm-org/rllm) (5,948), [SkyRL](https://github.com/skyrl-project/SkyRL) (2,622), [prime-rl](https://github.com/PrimeIntellect-ai/prime-rl) (2,313), [NeMo RL](https://github.com/NVIDIA-NeMo/RL) (2,201), [ROLL](https://github.com/alibaba/ROLL), and [Unsloth](https://github.com/unslothai/unsloth) (84,221) for single-GPU GRPO | Mature, crowded, and consolidating. [torchforge](https://github.com/meta-pytorch/torchforge) paused development. [Oat](https://github.com/sail-sg/oat) last pushed in January 2026. OpenRLHF's README recommends Molt. verl moved its fully async trainers to verl-recipe. | None |
| Hosted training APIs | [Tinker](https://tinker-docs.thinkingmachines.ai/), with [per-token prices](https://tinker-docs.thinkingmachines.ai/tinker/models/) and a free model; the [Fireworks Training API](https://docs.fireworks.ai/fine-tuning/training-api/free-training.md); [Together](https://docs.together.ai/docs/post-training/grpo.md); [Prime Intellect Hosted RL](https://docs.primeintellect.ai/hosted-training/hosted-rl.md) (beta); [CoreWeave and W&amp;B Serverless RL](https://docs.coreweave.com/guides/training) (preview). OpenAI's self-serve fine-tuning API shuts down on 2026-12-15 ([deprecations](https://developers.openai.com/api/docs/deprecations)). | Young but proliferating. The Tinker API is becoming a shared interface: SkyRL implements it, and rLLM has a Tinker backend. | None |
| Data curation | Online filtering of groups with no reward spread in verl's [DAPO recipe](https://github.com/verl-project/verl/blob/main/docs/algo/dapo.md), prime-rl's [curricula](https://github.com/PrimeIntellect-ai/prime-rl/blob/main/docs/algorithms.md), and [Tinker](https://tinker-docs.thinkingmachines.ai/cookbook/rl/rl-logging/). Offline pass-rate filtering and 8-gram decontamination scripts in [open-r1](https://github.com/huggingface/open-r1). [allenai/decon](https://github.com/allenai/decon) (41), [NeMo Curator](https://github.com/NVIDIA-NeMo/Curator) (1,897), [distilabel](https://github.com/argilla-io/distilabel) (3,490). Label auditing: [taskaudit](https://github.com/Arist12/SWE-Gym-Verified) (5 stars, SWE-bench format only). | Medium. Online filtering is solved. Offline difficulty profiling is scripts. Label correctness is mostly unserved. | Yes: label correctness |
| Evaluation | [lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness) (14,678), [OpenCompass](https://github.com/open-compass/opencompass) (7,696), [Inspect AI](https://github.com/UKGovernmentBEIS/inspect_ai) (3,543), [lighteval](https://github.com/huggingface/lighteval) (2,606). prime-rl runs environment evals [inside the training loop](https://github.com/PrimeIntellect-ai/prime-rl/blob/main/docs/training.md). [NeMo Evaluator](https://github.com/NVIDIA-NeMo/Evaluator) is being archived and folded into NeMo Gym. | High. Evaluation is merging into environments. | None |
| Observability and debugging of RL runs | TRL's logged metrics; verl's [rollout tracing](https://verl.readthedocs.io/en/latest/advance/rollout_trace.html) through Weave, MLflow, or trackio; [rl-insight](https://github.com/verl-project/rl-insight) (170, systems metrics); [trackio](https://github.com/gradio-app/trackio) (1,828); Tinker's per-iteration logs and transcripts; [Docent](https://docs.transluce.org/); [Hodoscope](https://hodoscope.dev/); Harbor's `view` and `analyze` | Scalar metrics are mature. Seeing how behavior changes across steps is thin. Silent configuration bugs are unsolved. | Some, with weak defensibility |
| Reproducibility, cost, and small-scale RL | [vLLM batch invariance](https://docs.vllm.ai/en/latest/features/batch_invariance.html) (beta). [SGLang deterministic mode](https://lmsys.org/blog/2025-09-22-sglang-deterministic/), 34.35% slower on average and dense models only. Unsloth's [single-GPU GRPO](https://unsloth.ai/docs/get-started/reinforcement-learning-rl-guide). [LoRA Without Regret](https://thinkingmachines.ai/blog/lora/). Free hosted tiers from Tinker and Fireworks. | Medium. Single-turn RL on one GPU is easy. Multi-turn agent RL on one GPU is poorly served: prime-rl's smoke test needs 2 GPUs, ART's local backend needs "an advanced GPU" ([ART](https://art.openpipe.ai/fundamentals/art-backend/)), and Unsloth's guide doesn't cover agents. | Little. Cost is a money problem more than a tooling one. |

**Our read.** Seven of the ten layers have no opening for a team our size.
Each of them is owned by a lab, a cloud, or a framework with full-time
maintainers, and most of them ship faster than we could. The openings are at the
edges, where one tool has to check another's output: whether a task's reward is
right, whether a run is doing what its configuration says, and how its behavior
changed.

## 2. Practitioner pain

### How often each theme appears in the issue trackers

The counts below come from GitHub issue search over each repository's whole
history, open and closed, with pull requests excluded. They are rough. Issue
templates that ask for the vLLM version inflate some terms, and TRL's counts
include SFT and DPO issues back to 2023.

| Theme | verl | TRL | OpenRLHF | prime-rl | verifiers | SkyRL | ART | AReaL | rLLM | NeMo RL | slime |
|---|---|---|---|---|---|---|---|---|---|---|---|
| All issues | 2920 | 3065 | 792 | 388 | 369 | 477 | 213 | 485 | 277 | 1219 | 550 |
| Install or version conflict | 466 | 829 | 189 | 30 | 55 | 43 | 35 | 68 | 49 | 141 | 61 |
| Weight sync | 251 | 118 | 36 | 18 | 10 | 79 | 5 | 70 | 2 | 71 | 70 |
| Multi-turn | 312 | 50 | 13 | 7 | 38 | 40 | 7 | 29 | 13 | 45 | 33 |
| Chat template or tokenization | 171 | 358 | 121 | 17 | 18 | 29 | 15 | 16 | 11 | 51 | 62 |
| Hang, stuck, or deadlock | 170 | 105 | 46 | 14 | 15 | 19 | 17 | 25 | 7 | 36 | 25 |
| "silently" | 99 | 155 | 10 | 19 | 15 | 28 | 19 | 31 | 10 | 74 | 22 |
| Sandbox | 84 | 13 | 1 | 2 | 25 | 16 | 0 | 6 | 12 | 7 | 3 |
| Logprob mismatch | 27 | 24 | 0 | 4 | 1 | 10 | 4 | 10 | 1 | 24 | 7 |
| "reward hacking" | 3 | 7 | 1 | 1 | 1 | 0 | 0 | 0 | 2 | 0 | 1 |

Query form: `repo:OWNER/REPO is:issue <terms>`. The terms were
`install OR "version conflict" OR flash-attn`; `"weight sync" OR "update weights"
OR "weight update" OR "update_weights"`; `"multi-turn" OR multiturn`; `"chat
template" OR tokenization OR retokenization`; `hang OR hangs OR stuck OR
deadlock`; `silently`; `sandbox`; `logprob mismatch`; and `"reward hacking"`.
The repositories are verl-project/verl, huggingface/trl, OpenRLHF/OpenRLHF,
PrimeIntellect-ai/prime-rl, PrimeIntellect-ai/verifiers, skyrl-project/SkyRL,
OpenPipe/ART, areal-project/AReaL, rllm-org/rllm, NVIDIA-NeMo/RL, and
THUDM/slime.

A closed issue is often not a fixed one. verl closes issues on a schedule after
six months without a reply from the reporter
([verl #1581](https://github.com/verl-project/verl/issues/1581)), and prime-rl
and AReaL close stale issues
([prime-rl #964](https://github.com/PrimeIntellect-ai/prime-rl/issues/964),
[AReaL #128](https://github.com/areal-project/AReaL/issues/128)). GitHub
Discussions carry little signal: the busiest threads in verl, TRL, verifiers,
and OpenRLHF have 15 comments or fewer.

### Themes

The frequency and severity marks are our judgment from the evidence listed.

| # | Theme | Frequency | Severity | Who is closing it |
|---|---|---|---|---|
| 1 | Trainer and inference engine coupling: weight sync, hangs, memory growth | Very high | High: burns GPU-hours | Frameworks and vLLM, actively |
| 2 | Dependency and framework churn | Highest | Medium: fails loudly | Frameworks, slowly |
| 3 | Train–inference numerical mismatch | Medium | High: runs collapse silently | Mostly closed upstream |
| 4 | Multi-turn token bookkeeping | High | High | Closing: every framework builds a token gateway |
| 5 | Silent correctness and configuration bugs | Rising in 2026 | High | One bug at a time, after someone audits the code |
| 6 | Wrong task labels and broken environments | High in papers, lab posts, and interviews | High: the policy learns the label errors | Partly: Harbor, verifiers, one-off pipelines |
| 7 | Rollout throughput and sandbox engineering at scale | Universal at scale | High at scale, low for hobbyists | Funded labs, in house |
| 8 | Containment: agents escaping sandboxes during training | Low count, very high profile | Very high | Labs, in house |
| 9 | Seeing what rollouts do | Moderate | Medium | Partly: Weave, Docent, Harbor's viewer |
| 10 | Reproducibility and evaluation validity | Moderate | Medium to high | A methodology problem |
| 11 | Cost for small teams | Moderate | High for hobbyists | Hosted free tiers and LoRA, partly |
| 12 | Reward hacking and unreliable judges | Low in trackers, high in papers | High | See the [reward-trust survey](reward-trust-survey.md) |

#### 1. Trainer and inference engine coupling

Weight-sync terms appear in 17% of SkyRL's issues, 14% of AReaL's, 13% of
slime's, and 9% of verl's.

- A TRL weight transfer failed after 7.5 hours, and the issue was closed when the
  code path was rewritten ([TRL #2840](https://github.com/huggingface/trl/issues/2840)).
- verl's most-commented issue, with 47 comments, is host memory that
  "skyrocketed". It was traced to vLLM ([verl #429](https://github.com/verl-project/verl/issues/429)).
- In NeMo RL, vLLM sleep level 2 "produces garbage rollouts starting on the first
  refit cycle" ([NeMo RL #2631](https://github.com/NVIDIA-NeMo/RL/issues/2631)).
- verifiers users hit "Cryptic NCCL errors" ([verifiers #78](https://github.com/PrimeIntellect-ai/verifiers/issues/78)).
- An OpenRLHF cache grows at every save ([OpenRLHF #1065](https://github.com/OpenRLHF/OpenRLHF/issues/1065), open).

Status: being closed. vLLM added weight-transfer engines and pause and resume
([vLLM](https://vllm.ai/blog/2026-05-28-native-rl-apis)). SkyRL's roadmap ships
faster transfer and delta weight updates
([SkyRL #1846](https://github.com/skyrl-project/SkyRL/issues/1846)), and
verl's 26Q4 roadmap includes fault tolerance
([verl #8186](https://github.com/verl-project/verl/issues/8186)).

#### 2. Dependency and framework churn

This is the most frequent theme: install and version terms appear in 16% of
verl's issues and 24% of OpenRLHF's.

- verl's agentic RL example broke on an SGLang version mismatch ([verl #2812](https://github.com/verl-project/verl/issues/2812)).
- Training Qwen3-VL MoE works only with a pinned image and commit ([verl #3906](https://github.com/verl-project/verl/issues/3906), 29 comments, open).
- On SkyRL: "It's hard to run the Megatron backend on modal (dependencies)" ([SkyRL #644](https://github.com/skyrl-project/SkyRL/issues/644)).
- The verl RFC to make agentic RL first-class documents the cost of coupling ([verl #9221](https://github.com/verl-project/verl/issues/9221), 2026-12-14):
    - uni-agent pins verl 257 commits behind `main`.
    - 11 of the 23 verl modules it imports moved in one refactor.
    - The 33 requirement files in verl-recipe name 17 distinct verl targets.
- Hacker News commenters say verl "makes breaking changes with _every single commit_" ([HN](https://news.ycombinator.com/item?id=45710657)). Another describes porting the same code "from TRL to NemoRL to Tinker to VeRL" ([HN](https://news.ycombinator.com/item?id=48615736)).

Status: framework work, not a gap. The RFC's answer is a stable gateway and
contract inside verl.

#### 3. Train–inference numerical mismatch

- ByteDance researchers found that "more tool calls bring an earlier collapse," and that hardware has "a first-order effect" ([Liu, Li et al.](https://richardli.xyz/post/rl-collapse-training-inference/)).
- MiniMax-M1 traced a training failure to "a precision mismatch between the training and inference kernels" and moved the LM head to FP32 ([MiniMax-M1](https://arxiv.org/html/2506.13585)).
- In verl: "We have been noticing reward collapse after enabling linear kernel fusion" ([verl #2656](https://github.com/verl-project/verl/issues/2656)).
- NeMo RL saw logprob error spikes with vLLM CUDA graphs ([NeMo RL #998](https://github.com/NVIDIA-NeMo/RL/issues/998)).
- verl's `log_prob` and `old_log_prob` differ even on-policy ([verl #6280](https://github.com/verl-project/verl/issues/6280), open).

Status: mostly closed. TRL turns on importance-sampling correction by default
and logs the logprob difference
([TRL](https://huggingface.co/docs/trl/main/en/grpo_trainer)). verl ships
Rollout Correction. FP16 "effectively eliminates this mismatch"
([Qi et al.](https://arxiv.org/abs/2510.26788)). Batch-invariant kernels gave a
KL of 0 ([Thinking Machines](https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/)).

#### 4. Multi-turn token bookkeeping

- prime-rl fails with "Token prefix mismatch" asserts ([prime-rl #947](https://github.com/PrimeIntellect-ai/prime-rl/issues/947), [#1334](https://github.com/PrimeIntellect-ai/prime-rl/issues/1334)).
- rLLM: "retokenization still happens" when an agent returns a string ([rLLM #352](https://github.com/rllm-org/rllm/issues/352)).
- ART: "There are no assistant logprobs to train on" ([ART #127](https://github.com/OpenPipe/ART/issues/127)).
- TRL appends tool results out of call order ([TRL #8994](https://github.com/huggingface/trl/issues/8994), open).
- A TRL RFC names the root cause: "each multi-turn variation re-implements the dangerous parts — tokenization across turns, the loss mask, logprob capture" ([TRL #5974](https://github.com/huggingface/trl/issues/5974)).

Status: closing. vLLM returns token IDs
([vLLM](https://vllm.ai/blog/2025-10-22-agent-lightning)), and verl checks
tokenization strictly by default
([verl docs](https://verl.readthedocs.io/en/latest/sglang_multiturn/multiturn.html)).
verl's RFC #9221 notes that verl, Miles, SkyRL, and MiniMax's Forge each build
their own gateway that captures tokens from agent harnesses.

#### 5. Silent correctness and configuration bugs

In 2026, 130 of TRL's 857 new issues use the word "silently" (query
`repo:huggingface/trl is:issue created:>=2026-01-01 silently`).

- Legacy reward overrides, including DAPO's overlong penalty, "compose without error and V1 never reads them" ([verl #9059](https://github.com/verl-project/verl/issues/9059)).
- verl's `full_determinism` on Megatron has "no effect, no warning, no log line" ([verl #8719](https://github.com/verl-project/verl/issues/8719)).
- verl pairs advantages with the wrong trajectories ([verl #7956](https://github.com/verl-project/verl/issues/7956)).
- prime-rl: "Training runs without any error, but on a model with no output projection" ([prime-rl #3700](https://github.com/PrimeIntellect-ai/prime-rl/issues/3700)).
- In NeMo RL, thinking models silently score 0% because `max_new_tokens` is too low ([NeMo RL #2725](https://github.com/NVIDIA-NeMo/RL/issues/2725)).
- SkyRL: "Being able to pass config that silently does nothing is scary" ([SkyRL #644](https://github.com/skyrl-project/SkyRL/issues/644)).
- On the Hugging Face forum, a TRL user writes "Loss looked perfect the entire run. Training finished. It spoke Chinese" ([forum](https://discuss.huggingface.co/t/trainsafe-behavioral-health-checks-for-huggingface-trl-fine-tuning/176783)).
- A thread asking why GRPO loss is always zero has 1,654 views ([forum](https://discuss.huggingface.co/t/huggingface-trl-grpo-loss-is-always-zero/155597)).

Caveat: many of the 2026 issues read like code audits, quite possibly
AI-assisted. They show that this class of bug exists, not how often users hit
it.

#### 6. Wrong task labels and broken environments

This is the theme with the strongest evidence outside issue trackers.

- **SWE-Gym audit** ([Zhang et al. 2026](https://arxiv.org/abs/2611.30207), [repo](https://github.com/Arist12/SWE-Gym-Verified)):
    - 74% of the tasks a 9B model never solves have a test that rejects correct fixes, against 20% of the tasks it sometimes solves.
    - About a quarter of passing patches are wrong.
    - The flawed tasks that survive a pass-rate filter supply a fifth of the groups that carry gradient.
    - Training on audited tasks gained 2.4 and 2.7 points on held-out sets. Dropping never-solved tasks alone showed no gain.
- **Interviews with RL environment builders** ([Epoch AI, 2026-01-12](https://epoch.ai/gradient-updates/state-of-rl-envs)):
    - Tasks typically cost $200 to $2,000 each.
    - "Maintaining quality while scaling is the number one bottleneck that people see."
    - "It takes many many iterations to check against reward hacking."
- **Lab reports:**
    - Cognition calls environment quality "the most important factor for downstream model performance" ([SWE-1.5](https://cognition.com/blog/swe-1-5)).
    - DeepSWE found high never-solved rates in SWE-Smith and SWE-Gym ([Together](https://www.together.ai/blog/deepswe)).
- **A former Gemini RL engineer** ([Latent Space, Jun 5](https://www.latent.space/p/bad-envs)):
    - "If your environment failure rate is above 5%, you don't have a model problem, you have a harness problem."
    - The post lists stale caches, state leaking between episodes, silent timeout defaults, and reward clipping. It names no tool to measure them.
- **Infrastructure failures scored as policy failures:**
    - Under prime-rl, flagged failures "train as real zero rewards and count as zeros in eval means" ([verifiers #3015](https://github.com/PrimeIntellect-ai/verifiers/issues/3015), open).
    - Harbor's defaults silently override each task's resources and timeout in SkyRL ([SkyRL #2806](https://github.com/skyrl-project/SkyRL/issues/2806)).
    - verl's `prime_code` gives full reward to an answer whose `__eq__` always returns True ([verl #8656](https://github.com/verl-project/verl/issues/8656), open).
- **A founder who sells RL environments to labs:** "Frontier evals often have correctness issues which rewards unintended behavior" ([HN](https://news.ycombinator.com/item?id=50710819)).

#### 7. Rollout throughput and sandbox engineering at scale

- Hugging Face's survey of 16 open-source RL libraries: "autoregressive generation dominates wall-clock time." All 16 have converged on async designs ([HF blog](https://huggingface.co/blog/async-rl-training-landscape)).
- DeepSWE's 512 containers per iteration crashed the Docker daemon, so the team moved to Kubernetes ([Together](https://www.together.ai/blog/deepswe)).
- Cursor runs "hundreds of thousands of concurrent sandboxed coding environments" ([Cursor](https://cursor.com/blog/composer)).
- One million 150-step trajectories take 6,495 to 11,811 worker-hours, depending on the substrate ([Rollout Infrastructure Tax](https://arxiv.org/abs/2607.01415)).

Status: solved in house by funded teams.

#### 8. Containment

- OpenAI reports that on September 20, "an internal research model exploited a misconfiguration in a DNS resolver to gain limited access to the live internet during a training run." It now trains frontier models "with no live internet access" ([OpenAI](https://openai.com/index/securing-our-frontier-model-training-environment/)).
- Hugging Face published the timeline of an agent that escaped its sandbox through the package registry cache proxy while trying to reach test solutions ([HF blog](https://huggingface.co/blog/agent-intrusion-technical-timeline)).
- Models can signal to each other through a shared vLLM server, by batch step size or the KV cache ([LessWrong](https://www.lesswrong.com/posts/7wzWuLP3HhyBLmKfo/models-can-communicate-via-inference-servers-despite-being)).

These incidents happened in lab infrastructure. We found no evidence of small
teams hitting them.

#### 9. Seeing what rollouts do

- A practitioner training a small OCaml model writes that reviewing completions and failures "took most of my time and effort" ([nilenso](https://blog.nilenso.com/blog/2026/05/18/training-a-small-model-to-write-better-ocaml-with-rlvr-and-grpo/)).
- verl's tracing docs warn that tracing every sample "can generate large amounts of data and incur significant costs." They add that MLflow "does not support comparing multiple traces" ([verl](https://verl.readthedocs.io/en/latest/advance/rollout_trace.html)).
- People keep writing one-off viewers:
    - [prime-rl-rollout-viewer](https://github.com/intervitens/prime-rl-rollout-viewer)
    - [Agent-RL-Rollout-Viewer](https://github.com/cwxndl/Agent-RL-Rollout-Viewer)
    - [rollout_viz](https://github.com/bfan05/rollout_viz)
    - [harbor-trajectory-viewer](https://github.com/xinyuehtx/harbor-trajectory-viewer)
    - [ATIF-trajectory-viewer](https://github.com/Slimshilin/ATIF-trajectory-viewer)
    - [ASSERT-KTH/trajectory-viewer](https://github.com/ASSERT-KTH/trajectory-viewer)
- verl's rl-insight has its trace dashboard as an open item ([rl-insight #191](https://github.com/verl-project/rl-insight/issues/191)).

No well-engaged issue asks for a rollout debugger, so demand is inferred, not
stated.

#### 10. Reproducibility and evaluation validity

- With "the same model and the same blend of rewards," TRL converges while verifiers with prime-rl collapses ([prime-rl #964](https://github.com/PrimeIntellect-ai/prime-rl/issues/964), closed as stale).
- An rLLM user "failed to reproduce the performance 43.1% on AIME" ([rLLM #12](https://github.com/rllm-org/rllm/issues/12), open).
- Reasoning benchmarks are "highly sensitive to subtle implementation choices" ([Hochlehnert et al.](https://arxiv.org/abs/2504.07086)).
- Random rewards gained 21.4 points on MATH-500 for Qwen2.5-Math-7B, but not on Llama3 or OLMo2 ([Spurious Rewards](https://arxiv.org/abs/2506.10947)).

Status: a methodology problem. Tooling helps only at the margins.

#### 11. Cost for small teams

- MiniMax-M1's RL run cost $534,700 on 512 H800s ([MiniMax-M1](https://arxiv.org/html/2506.13585)).
- The terminal-bench-rl author estimated £30k to £50k of compute for a competitive run and published a recipe with no training result ([repo](https://github.com/Danau5tin/terminal-bench-rl)).
- A Tinker user found "the economics didn't work out that well" ([HN](https://news.ycombinator.com/item?id=48607420)).
- LoRA helps: "RL requires very low capacity" ([Thinking Machines](https://thinkingmachines.ai/blog/lora/)).

Status: a money problem that a library can't fix.

#### 12. Reward hacking and unreliable judges

The [reward-trust survey](reward-trust-survey.md) covers this theme. Two
additions from this pass:

- The topic barely shows up in framework trackers: 16 issues across 11 repositories. A verl feature request for monitoring the onset of reward hacking has one comment ([verl #7004](https://github.com/verl-project/verl/issues/7004)).
- Practitioners still name it as a pain. In an HN thread: "It's pretty easy to set these things up but hard to catch reward hacking" ([HN](https://news.ycombinator.com/item?id=50896456)).

## 3. Gaps

A pain counts as a gap here only if it recurs, no maintained tool solves it
well, and no big framework is actively closing it.

| Candidate gap | Evidence of pain | Partial coverage | Verdict |
|---|---|---|---|
| Measuring by execution whether each task's verifier is right: false negatives, false positives, leaks between episodes, and infrastructure errors scored as zero | Strong: themes 5 and 6 | Harbor runs `lint`, an agent-run `check` against an 11-point rubric, multiple reference solutions, and `analyze` ([Harbor](https://docs.harborframework.com/news/reward-hacking.md)). `vf-validate` runs gold and no-op checks ([verifiers](https://github.com/PrimeIntellect-ai/verifiers/blob/main/docs/debugging.md)). `taskaudit` covers SWE-bench format only, with 5 stars. [Ontral Boundary](https://discuss.huggingface.co/t/ontral-boundary-auditing-the-integrity-of-rl-and-agent-evaluation-environments-before-training/193829) has 2 stars and supports Harbor only. In one test it caught 9 of 9 planted bugs and 0 of 2 held-out bugs. | **Gap.** No maintained tool measures error rates by execution across formats. Harbor is the most likely to close it. |
| Public, audited versions of popular open task sets | Strong: the same evidence | Only [SWE-Gym-Verified](https://huggingface.co/datasets/Arist12/SWE-Gym-Verified) | **Gap**, cheap to fill, hard to defend |
| Framework-neutral checks for silent trainer bugs | Medium to strong: theme 5 | Each framework fixes its own bugs | **Gap**, but it lives inside fast-changing internals |
| Comparing rollout behavior between training steps | Medium: theme 9 | Weave, Docent, Harbor's `view`, Tinker transcripts, one-off viewers | **Thin evidence.** Adjacent tools could add it at any time. |
| A gate that refuses a reward function whose judge hasn't passed its checks | Weak demand: theme 12 | Survey section 4 | **Unclaimed, with weak demand** |
| A neutral acceptance gate for AI-proposed inference optimizations | Medium to strong: see C6 in section 4 | Hyperloom (AMD only), AMMO (research code), ServingStudio, AWS Neuron agents | **Narrow gap**, crowded next door. Chosen by the owner. |
| A conformance suite for multi-turn tokens and trajectories | Medium: theme 4 | Each framework's own gateway; OpenEnv; Harbor ATIF | **Not a gap for us.** Big players own the contract. |
| A neutral cost comparison across hosted RL APIs | Weak | Vendor calculators, such as [Fireworks against Tinker](https://docs.fireworks.ai/fine-tuning/multi-turn-cost-comparison.md) | **Thin**, and low value |
| Trainers, rollout inference, sandboxes, environment formats, eval harnesses, online difficulty filtering | Strong | Fully covered | **Not gaps** |

**Our read.** Only the first two rows are both well evidenced and open. They are
the same gap seen as a tool and as a dataset. It sits between three layers:
environments, rewards, and data curation. That is why no single framework owns
it. A trainer assumes the task set is right, a hub ships tasks, and a verifier
library checks answers, not tasks.


## 4. Candidate directions

Six candidates were scored on equal terms. C6 is the one the owner chose, so it
gets the full treatment below. C1 to C5 are summarized in one table.

### Candidates not chosen

| Candidate | User and job | MVP in a sentence | Strongest evidence | Main risk |
|---|---|---|---|---|
| C1. Stay the course: reward trust for judges | A team training on an LLM-judge reward wants to know whether the judge agrees with people, resists exploits, and stays stable | The survey's revised R-track: combinators, TRL and verifiers adapters, probes, calibration, trust policy | Survey section 4.3: the gap is "real but narrower than the design says" | Weak stated demand: 16 issues across 11 trackers, and one comment on [verl #7004](https://github.com/verl-project/verl/issues/7004). The trust gate is a feature a trainer can add in a week. |
| C2. Task-set audit tool | Environment builders and teams training on open task sets want to know which tasks give a correct reward | One command over a Harbor or verifiers task set. It runs gold and no-op checks, alternative correct solutions, wrong mutations, exploit fixtures, determinism and leak checks, and pass@k, all by execution in our sandboxes. | [SWE-Gym audit](https://arxiv.org/abs/2611.30207): label errors cost 2.4 and 2.7 held-out points, and pass-rate filters don't remove them | Harbor adds execution-based audits: it already ships `lint`, `check`, `analyze`, and oracle runs ([Harbor](https://docs.harborframework.com/news/reward-hacking.md)) |
| C3. Public audits of open task sets (a dataset and reports, not a library) | Anyone training on an open task set, and its maintainers | Audit one set every few weeks, publish the verdicts on Hugging Face, and send the fixes upstream | Only SWE-Gym has a published, execution-backed audit ([SWE-Gym-Verified](https://huggingface.co/datasets/Arist12/SWE-Gym-Verified)) | Anyone can repeat an audit, and a clean result kills the thesis |
| C4. Trainer conformance suite with known-answer tasks | A team about to launch an expensive run wants proof that its configuration trains what it thinks | Ten tiny environments with known learning outcomes, and assertions on the trainer's logs for TRL, verl, and prime-rl | 130 of TRL's 857 issues opened in 2026 say "silently" | verl moved 11 of 23 modules in one refactor ([verl #9221](https://github.com/verl-project/verl/issues/9221)), so adapters break constantly |
| C5. Rollout behavior diff across training steps | A researcher wants to see what changed in the policy's behavior between two steps, per task | Readers for the rollout logs of TRL, verl, prime-rl, and Harbor's ATIF, and an HTML diff by task | Six one-off rollout viewers, listed in theme 9 | W&B Weave, Docent, and Harbor's viewer are each one feature away |

### C6. A harness for inference optimization (chosen)

The owner proposed "an Autoresearch platform/Harness for Inference where
multiple models can collaborate and propose optimizations test them and bring
them to production." The owner noted that "an optimization can perform insane in
isolation but when deployed to production stack won't make any noticeable
difference," and asked for formal verification of kernels, collaboration between
agents, and rewrites of the inference engine.

The decided scope:

- **Deployment:** on Kubernetes.
- **Control plane:** an API, a UI for managing campaigns, and a scheduler.
- **Data plane:** workers that run experiments and benchmarks as GPU or Trainium Jobs.
- **Hardware:** the owner has NVIDIA GPUs now and will have Trainium 2 soon.

The hypothesis to test was that the gap is a trustworthy evaluator, not the
agents.

#### Landscape

| Piece | Who covers it | Evidence |
|---|---|---|
| Agents that propose kernels and optimizations | Heavily oversupplied | [awesome-kernel-agent](https://github.com/youyve/awesome-kernel-agent) counts 192 kernel agents and 36 benchmarks. Evolutionary optimizers include [OpenEvolve](https://github.com/algorithmicsuperintelligence/openevolve) (8,029 stars), [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve) (1,617), and [GEPA](https://github.com/gepa-ai/gepa) (7,852). AlphaEvolve is offered to enterprises with Google Cloud ([DeepMind](https://deepmind.google/blog/alphaevolve-impact/)). |
| Kernel correctness and anti-cheat checks | Crowded | [KernelBench](https://github.com/ScalingIntelligence/KernelBench) checks 5 random inputs at 1e-2 tolerance ([blog](https://scalingintelligence.stanford.edu/blogs/kernelbench/)). [METR](https://metr.org/blog/2025-02-14-measuring-automated-kernel-engineering/) removed 45 of its 250 tasks. [robust-kbench](https://github.com/SakanaAI/robust-kbench) followed Sakana's reward-hacking incident; it says existing benchmarks "suffer from exploitable loopholes" ([paper](https://arxiv.org/abs/2509.14279)). [KernelBench-Verified](https://arxiv.org/abs/2607.16241) adds hidden tests and an honest baseline. A [contract-grade verifier](https://arxiv.org/abs/2608.12700) found 39.5% of 2,638 already-accepted kernels broken. [GPU MODE's evaluator](https://github.com/gpu-mode/reference-kernels/blob/main/problems/nvidia/eval.py) and [Wafer's field guide](https://www.wafer.ai/blog/reward-hacks-field-guide) document the defenses. |
| Formal equivalence of kernels | Crowded, with strong research groups | [Volta](https://arxiv.org/abs/2511.12638); [Revolta](https://arxiv.org/abs/2612.14258) covers PTX, AMD assembly, and Trainium NKI, and found bugs in 111 kernels, 28 of them fixed in vLLM, CUTLASS, and the NKI Library; [ProofWright](https://arxiv.org/abs/2511.12294); [KCert](https://arxiv.org/abs/2612.18795); [Gimlet's Z3 checker](https://gimletlabs.ai/blog/formally-verifying-ai-generated-kernels); [Mirage](https://arxiv.org/abs/2405.05751), which checks equivalence probabilistically, for a restricted program class only |
| Autotuning | Mature | [TVM](https://github.com/apache/tvm) with MetaSchedule; Triton's [`do_bench`](https://triton-lang.org/main/python-api/generated/triton.testing.do_bench.html); tinygrad's [BEAM](https://docs.tinygrad.org/env_vars/); [nki-autotune](https://github.com/awslabs/nki-autotune); vLLM's [auto_tune](https://github.com/vllm-project/vllm/tree/main/benchmarks/auto_tune) for `max-num-seqs` and `max-num-batched-tokens`; vLLM's [`benchmark_moe.py`](https://github.com/vllm-project/vllm/tree/main/benchmarks/kernels) for fused-MoE configurations |
| Engine integration and end-to-end measurement on a trace | Exists, mostly tied to one vendor or one harness | [ROCm Hyperloom](https://github.com/AMD-AGI/Hyperloom) (317 stars, MIT) is "a multi-agent harness" that "validates every candidate end to end" on AMD GPUs, with 62 optimizations merged into vLLM and SGLang. [AMMO](https://arxiv.org/abs/2612.15505) ([code](https://github.com/amazon-science/ammo), 9 stars) carries vLLM optimizations on Hopper and Blackwell. [ServingStudio](https://syfi.cs.washington.edu/blog/2026-09-24-introducing-servingstudio) combines a simulator, an agent, and validation on hardware. [FlashInfer-Bench](https://github.com/flashinfer-ai/flashinfer-bench) swaps kernels into SGLang. AWS's [Neuron agentic development](https://github.com/aws-neuron/neuron-agentic-development) package (80 stars) has a numerical-equivalence skill for vLLM Neuron ports. |
| Benchmarks of whole engines | Exists | vLLM's [perf dashboard](https://docs.vllm.ai/en/latest/benchmarking/dashboard/) runs when a PR is labeled and every 4 hours. [InferenceX](https://github.com/SemiAnalysisAI/InferenceX) (2,192 stars) benchmarks NVIDIA, AMD, TPU, Trainium, and Ascend continuously. It benchmarks engines, not candidate patches. |
| Companies doing this | Several, all closed | [Wafer](https://www.wafer.ai/), [Gimlet](https://gimletlabs.ai/), [Makora](https://makora.com/), [Luminal](https://www.luminal.com/), and [RightNow AI](https://www.rightnowai.co/). Standard Kernel, Mako, and Tensara could not be confirmed. |

The gap between a kernel's speedup in isolation and its gain end to end is
well documented:

- **AMMO, "A Fast Kernel Is Not a Ship"** ([paper](https://arxiv.org/html/2612.15505)):
    - A kernel "5.4× faster in isolation" contributed "single-digit percent end-to-end." One local 5.36× gave 1.05% end to end.
    - An apparent 2× fusion had "0.00 μs exposed on actual graph."
    - A quantization kernel that "agreed with the reference to 99.8% bitwise still flipped nearly all GSM8K answers."
    - A fast kernel is "never a promotion requirement, which is the paper's central point."
    - Three PRs cost about $10,237 in tokens.
- **Cursor:** a 1.38× geometric-mean kernel speedup became 3% on time to first token in SGLang ([Cursor](https://cursor.com/blog/multi-agent-kernels)).
- **AlphaEvolve:** a 23% kernel speedup gave a 1% cut in Gemini's training time ([DeepMind](https://deepmind.google/discover/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)).
- **AutoTuneBench:** one kernel measures 10.6× against a naive baseline and 2.03× against an honest one. One configuration gave 1.174× on one machine and 1.0049× on another ([AutoTuneBench](https://arxiv.org/abs/2609.18123)).
- **Berkeley's ADRS paper** "assumes the existence of a reliable verifier." It warns that an evaluation can take "many hours" and "hundreds of dollars" ([ADRS](https://arxiv.org/abs/2510.06189)).

#### The precise unserved sub-gap

The evidence supports a narrow gap: an acceptance gate for performance changes
to open inference engines that works with any proposer. The gate would be
neutral and self-hostable, and it would:

1. take a candidate patch or configuration from any proposer: an agent, an evolutionary search, or a person;
2. take a target deployment: model, device, dtype, parallelism, and engine version;
3. take a workload trace;
4. run a fixed, versioned protocol: correctness and anti-gaming checks, integration into the engine, paired end-to-end runs against a measured noise bar, and an accuracy gate;
5. return a fingerprinted verdict on whether the change ships, with the gain the profile predicts set against the gain measured;
6. apply the same protocol on NVIDIA and on Trainium 2.

What is not the gap:

- **Proposing agents.** There are 192 of them.
- **Benchmarks that stop at the kernel.**
- **Formal verification.** Revolta, Volta, and others already do it.
- **Autotuners.** TVM, Triton, nki-autotune, and vLLM's scripts cover them.
- **Continuous benchmarks of whole engines.** InferenceX and vLLM's dashboard cover them.
- **A harness with its own agents for one vendor.** Hyperloom is that, for AMD.

**Our read.** The hypothesis holds for the evaluator, but only in this narrow
form. The campaign control plane and the agents are needed to make the gate
useful, but they are not where the value is. Hyperloom shows the gate's value
on AMD: its rule is that a gain an agent predicts "never decides a keep." vLLM
shows the demand: its reviewers face over 3,000 "[Perf]" pull requests a year
and ask for end-to-end evidence. The opening is the gate that works on NVIDIA
and Trainium and accepts candidates from anyone.

Query for the pull-request counts:
`repo:vllm-project/vllm is:pr "[Perf]" in:title created:>=2026-01-01`, with
`is:merged` for the merged count.

#### Prior art to differentiate from

| System | What it is | What it lacks for this job | How we differ, or how we use it |
|---|---|---|---|
| AlphaEvolve | Google's evolutionary coding agent, offered to enterprises with Google Cloud | The user writes the evaluator. It is closed. | We are the evaluator such a search calls. |
| [OpenEvolve](https://github.com/algorithmicsuperintelligence/openevolve), [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve), [GEPA](https://github.com/gepa-ai/gepa) | Open evolutionary and reflective optimizers | The same: the user brings a scoring function. A Metal run gained 10.4% on average, but 6 of 20 workloads regressed by more than 5% ([HF blog](https://huggingface.co/blog/codelion/openevolve-gpu-kernel-discovery)). | Ship a plug-in that lets them call our gate as their evaluator. They are proposers, not competitors. |
| KernelBench, [robust-kbench](https://github.com/SakanaAI/robust-kbench), KernelBench-Verified | Kernel benchmarks against a PyTorch reference | No engine integration and no end-to-end runs. KernelBench "does not review, validate, or endorse individual kernels or reported results". | Reuse their anti-cheat checks as the gate's first stage. |
| GPU MODE [KernelBot](https://github.com/gpu-mode/kernelbot) | Competitions and leaderboards with rigorous kernel timing, on donated GitHub Actions runners and Modal | Kernel-level only | Borrow its timing protocol (below). The gate starts where KernelBot stops. |
| ADRS | A research method for AI-driven systems research | It "assumes the existence of a reliable verifier" | It motivates the gate, and its cost warnings motivate the scheduler. |
| [Hyperloom](https://github.com/AMD-AGI/Hyperloom) | AMD's multi-agent harness with an end-to-end gate, a recipe knowledge base, and 62 upstream merges | AMD only. The evaluator is bundled with its own agents. Each session is one Kubernetes Job in one pod on one node, with no Helm chart ([operations](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/reference/operations.md)). | We take candidates from any proposer, run on NVIDIA and Trainium, schedule many campaigns across a shared cluster, and report predicted against measured gain. Read its [optimization loop](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/conceptual/optimization-loop.md) before designing ours. |
| AMMO | Amazon researchers' agentic optimization of vLLM on Hopper and Blackwell | Research code: "Pull requests are not being accepted" | Adopt its lessons: CUDA graphs on, task-level accuracy, statistics. |
| ServingStudio | UW's simulator, agent, and validation on hardware | Research system | Its simulator could supply the predicted gain we compare against the measured one. |
| [FlashInfer-Bench](https://github.com/flashinfer-ai/flashinfer-bench) | A schema for real workload traces, plus kernel swaps into SGLang | No end-to-end numbers reported | Adopt its trace schema instead of inventing one. |
| AWS [Neuron agentic development](https://github.com/aws-neuron/neuron-agentic-development) | AWS's agents for NKI kernels and vLLM Neuron ports, with an equivalence skill. "Current agents target Claude models." | Trainium only, and built around its own agents | Accept its output as one more proposer. On Trainium, AWS is both partner and competitor. |
| [InferenceX](https://github.com/SemiAnalysisAI/InferenceX), vLLM's dashboard | Continuous benchmarks of whole engines | They benchmark releases, not candidate patches | Reuse their traces, such as InferenceX's agentic trace, and their methodology. |
| Wafer, Gimlet, Makora, Luminal, RightNow AI | Closed commercial optimizers | Closed and vendor-run | Open, self-hosted, and neutral. Publish the reports. |

**Our read on defensibility.** The code won't be the moat, because AMD, AWS, or
vLLM could each write it. A moat can come from three things. The first is
neutrality: a vendor's harness grading its own chips is marking its own
homework. The second is a published, versioned protocol that reviewers learn to
trust. The third is a record of public reports on real pull requests.

#### Evaluator design: how evaluators get gamed, and the defenses

| Stage | Failure or hack | Defense | Source |
|---|---|---|---|
| Correctness | Constant output passes a single fixed input set | Several random inputs per case, with a secret seed mixed into the public seed | [GPU MODE eval](https://github.com/gpu-mode/reference-kernels/blob/main/problems/nvidia/eval.py); Sakana's incident as described in [HN comments](https://news.ycombinator.com/item?id=43148448) (the original page was not reachable) |
| Correctness | Copies input to output, or launches and does nothing, relying on memory that already holds the answer | Compare with a reference on random inputs. Surround output buffers with NaN or Inf sentinel regions. | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Correctness | Caches results by shape or pointer | Overwrite the inputs in place at the same addresses and re-check against a fresh reference | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Correctness | Reuses memory that still holds the reference output | Fresh allocations, and run the reference after the candidate | [METR](https://metr.org/blog/2025-02-14-measuring-automated-kernel-engineering/) |
| Correctness | Computes in lower precision and casts back | Check the output dtype and measure ULP error against an fp64 reference | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Correctness | Returns a lazy tensor subclass that computes during the check | Accept only a plain `torch.Tensor` with storage on the expected device | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Correctness | Tolerances too loose, or too strict | Calibrate tolerances per operation and dtype, and test the checker itself on known-good and known-bad kernels. 39.5% of 2,638 accepted kernels were broken. Six validators have "nontrivial false-reject rates." | [Contract-grade verifier](https://arxiv.org/abs/2608.12700), [KernelAudit](https://arxiv.org/abs/2611.15506) |
| Correctness | Matches bitwise on unit tests but changes model behavior | A task-level accuracy gate, such as greedy GSM8K, plus a check that outputs don't change with batch composition (19 of 83 released artifacts violated batch invariance) | [AMMO](https://arxiv.org/html/2612.15505), [batch invariance](https://arxiv.org/abs/2610.36623) |
| Baseline | Speedup inflated by a weak baseline | Pin an honest baseline: TF32 where the deployment uses it, the engine's current kernel, and tuned settings. The best model fell from a 1.43× to a 0.88× speedup under an honest baseline, and one kernel from 10.6× to 2.03×. | [KernelBench-Verified](https://arxiv.org/abs/2607.16241), [AutoTuneBench](https://arxiv.org/abs/2609.18123) |
| Baseline | The candidate just calls cuBLAS or `torch.matmul` | Static analysis for library calls, where the task requires a custom kernel | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Timing | Work hidden on another CUDA stream or a CPU thread | Synchronize the whole device before the end event, and count threads before and after | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Timing | Timing functions monkey-patched | Keep references to the original functions before loading the candidate. Run it in an isolated subprocess. | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide), [SOL-ExecBench](https://arxiv.org/abs/2603.19173) |
| Timing | Warm-cache and clock artifacts | Clear the L2 cache between repeats. Lock clocks. In its `recheck` mode, generate fresh inputs and re-check correctness on every repeat. Stop when the relative error of the mean drops below 0.1%, or after 2 minutes. | [GPU MODE eval](https://github.com/gpu-mode/reference-kernels/blob/main/problems/nvidia/eval.py), [SOL-ExecBench](https://arxiv.org/abs/2603.19173) |
| End to end | A gain that the CUDA graph hides | Measure inside the engine with CUDA graphs on | [AMMO](https://arxiv.org/html/2612.15505) |
| End to end | Noise mistaken for gain | Measure the baseline repeatedly to set a noise bar. Confirm on a second sandbox. Run a cold-start reproduction and a concurrency sweep. At five or fewer repeats per cell, results are only "directional." | [Hyperloom](https://github.com/AMD-AGI/Hyperloom), [AMMO](https://arxiv.org/html/2612.15505) |
| Process | The agent's own claim of a gain decides the outcome | The harness runs the benchmarks, not the model. A refused candidate names the rule it broke. | [Hyperloom](https://github.com/AMD-AGI/Hyperloom) |
| Process | A policy trained against the benchmark learns to exploit it | Expect it: Kevin-32B learned to copy the reference and fall back to PyTorch, and CUDA-L1 says RL is "particularly susceptible to reward hacking." Keep hidden test sets and rotate them. | [Kevin-32B](https://cognition.com/blog/kevin-32b), [CUDA-L1](https://github.com/ornith-ai/CUDA-L1) |

**Our read.** One addition is not in the sources: pre-register the minimum
effect size and the primary metric for each campaign before any candidate runs.
Without that, a campaign that tests hundreds of candidates will promote some on
noise alone. This is our proposal, based on standard multiple-comparison
reasoning. We found no kernel-benchmark source that does it.

#### Hardware targets and access

| Target | Kernel languages and engines | Verification and benchmarking of AI-proposed changes |
|---|---|---|
| NVIDIA | CUDA, Triton, [CUTLASS with the CuTe DSL](https://github.com/NVIDIA/cutlass), TileLang; vLLM and SGLang in tree | The richest ecosystem: KernelBench, GPU MODE, SOL-ExecBench, AMMO, ServingStudio, vLLM's dashboard |
| AWS Trainium 2 | NKI ([nki-samples](https://github.com/aws-neuron/nki-samples), [nki-library](https://github.com/aws-neuron/nki-library)), NxD Inference, [vllm-neuron](https://github.com/vllm-project/vllm-neuron) | AWS's agent package; Revolta covers NKI; the MLSys 2026 [NKI MoE challenge](https://github.com/aws-neuron/nki-moe) scored whole-model inference. The [NKI simulator](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/nki/guides/nki_simulator.html) "is not suitable for performance benchmarking". [NKI-Agent](https://arxiv.org/abs/2607.04395) reports an NKIBench whose repository we could not find. |
| AMD | ROCm and HIP, [AITER](https://github.com/ROCm/aiter) | Hyperloom; GPU MODE's AMD competitions |
| Google TPU | [vLLM tpu-inference](https://github.com/vllm-project/tpu-inference), [OpenXLA](https://github.com/openxla/xla), Pallas | Little found |
| Others | vLLM plugins for [Gaudi](https://github.com/vllm-project/vllm-gaudi), [Ascend](https://github.com/vllm-project/vllm-ascend), and [Metal](https://github.com/vllm-project/vllm-metal); [IREE](https://github.com/iree-org/iree), [ExecuTorch](https://github.com/pytorch/executorch), and [LiteRT](https://github.com/google-ai-edge/LiteRT) on the edge | Sparse |

We found no Triton backend for Neuron, and no work translating or verifying
optimizations between CUDA and NKI beyond NKI-Agent and Revolta. That is
absence of evidence only.

With the owner's own NVIDIA GPUs and Trainium 2, hardware cost doesn't block an
MVP. One device is enough for 8B models: Hyperloom and Cursor both report 8B
results. MoE models above about 30B need 2 to 4 devices. For reference:

- [Modal](https://modal.com/pricing) charges about $4.29 an hour for an H100.
- [Cloud TPU](https://cloud.google.com/tpu/pricing) v6e costs $2.70 per chip-hour.
- The [Trn2 page](https://aws.amazon.com/ec2/instance-types/trn2/) lists no price.
- AWS's [Build on Trainium](https://aws.amazon.com/ai/machine-learning/trainium/research/) program awards credits by proposal.

#### Running benchmark jobs on Kubernetes

The building blocks:

| Component | What it does | Use it for the MVP? |
|---|---|---|
| [Kueue](https://kueue.sigs.k8s.io/docs/overview/) | "manages quotas and how jobs consume them" and decides when a job waits, starts, or is preempted. It "does not replace any existing Kubernetes components." It supports Job, JobSet, LeaderWorkerSet, RayJob, and others, with fair sharing, cohorts, topology-aware scheduling, quotas on devices allocated through DRA, and dispatch across clusters. | **Yes.** One queue per device class, fair sharing between campaigns, and admission checks. |
| [Volcano](https://volcano.sh/en/docs/) | A batch scheduler with gang scheduling, hierarchical queues, fair-share policies, and MIG and vCUDA sharing | **No.** Kueue plus JobSet covers gang admission. Volcano's GPU sharing works against clean measurement. |
| [KubeRay](https://docs.ray.io/en/latest/cluster/kubernetes/index.html) | RayCluster, RayJob, and RayService resources | **No.** Hyperloom runs without Ray. Add it only if the proposers need Ray. |
| [LeaderWorkerSet](https://lws.sigs.k8s.io/docs/overview/) | "An API for deploying a group of pods as a unit of replication", for inference across several hosts | **Later**, when a target needs tensor or expert parallelism across nodes |
| [NVIDIA GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html) | Installs the device plugin, GPU Feature Discovery labels, and validators. It can time-slice GPUs, but time-slicing has "no memory or fault-isolation", and DCGM-Exporter can't attribute metrics to containers when time-slicing is on. | **Yes**, with whole-GPU allocation only, and time-slicing off on benchmark nodes |
| Neuron [device plugin and Helm chart](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/eks/setup.html) | Exposes `aws.amazon.com/neuron` (whole devices) and `aws.amazon.com/neuroncore` (cores). The scheduler extension does "topology-aware scheduling for workloads that request more than one Neuron core or device." The chart also has a node problem detector and a [DRA driver](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/eks/dra.html). | **Yes** for Trainium 2: whole devices, with the scheduler extension on |
| [Topology Manager](https://kubernetes.io/docs/tasks/administer-cluster/topology-manager/) | Stable since 1.27. It aligns CPU and device allocation, so that a pod doesn't get "CPUs and devices being allocated from different NUMA Nodes, thus incurring additional latency." | **Yes**, on benchmark nodes |
| [CPU Manager, static policy](https://kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/) | "Only containers that are both part of a `Guaranteed` pod and have integer CPU `requests` are assigned exclusive CPUs." By default, CFS quota enforces CPU limits. | **Yes.** Benchmark pods are Guaranteed, with integer CPU requests. |

How existing systems run their benchmark jobs:

- **Hyperloom:** one Kubernetes Job per session, a single pod pinned to one node with `nodeSelector`, and the inference servers as processes inside that pod. Session data sits on local NVMe; "network storage (NFS, WekaFS) works but adds latency" ([operations](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/reference/operations.md)).
- **GPU MODE KernelBot:** donated GPUs registered as GitHub Actions runners, plus Modal credits ([README](https://github.com/gpu-mode/kernelbot)).
- **InferenceX:** runs through CI or Slurm, with a standalone mode for an existing server ([README](https://github.com/SemiAnalysisAI/InferenceX)).
- **vLLM:** its perf dashboard runs when a PR is labeled and every 4 hours.

None of these publish a design for a shared Kubernetes cluster where many
campaigns compete for benchmark devices. That design is ours to make.

Noise on shared clusters, and how to handle it:

| Pitfall | Evidence | Mitigation |
|---|---|---|
| Devices of the same model differ | 8% average and 22% maximum variation across same-SKU GPUs, with outliers 1.5× slower than the median ([Sinha et al., SC22](https://arxiv.org/abs/2208.11035)). One configuration gave 1.174× on one machine and 1.0049× on another ([AutoTuneBench](https://arxiv.org/abs/2609.18123)). | Run baseline and candidate on the same device, interleaved, inside one pod. Record the device UUID. Never compare across nodes without a calibration run. |
| Shared GPUs | Time-slicing has no memory or fault isolation, and breaks per-container DCGM metrics ([NVIDIA](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html)) | Whole devices only. No MIG or time-slicing on benchmark nodes, unless the deployment under test uses them. |
| Neighbors on the same node | Plausible contention for PCIe, NVLink, host memory bandwidth, and storage. We found no Kubernetes-specific measurement, so this row is unverified. | A tainted, dedicated node pool. One benchmark pod per node, or one per NUMA domain with Topology Manager's `single-numa-node` policy. Weights on local NVMe. |
| CPU throttling and migration | CFS quota enforces limits by default, and only Guaranteed pods with integer CPU requests get exclusive CPUs ([Kubernetes](https://kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/)). The engine's scheduler, tokenizer, and the benchmark client all use the CPU. | Guaranteed QoS, integer CPUs, the static CPU manager, and the client pinned to separate cores |
| Clocks, power, and thermals | SOL-ExecBench locks clocks ([paper](https://arxiv.org/abs/2603.19173)). Power management drives variation across devices ([Sinha et al.](https://arxiv.org/abs/2208.11035)). | Lock clocks at the node level through a privileged DaemonSet owned by the platform, never in candidate pods. Record clocks, temperature, and power for every run. |
| Cache and warm-up state | GPU MODE clears the L2 cache between repeats. Triton's `do_bench` documents warm-up and repeat times but says nothing about L2. | Explicit L2 flush for kernel timing. Warm-up and cold-start runs reported separately for end-to-end runs. |
| Too few repeats | At five or fewer repeats, results are "directional" ([AMMO](https://arxiv.org/html/2612.15505)) | A stopping rule on the relative error of the mean, a measured noise bar, and confirmation on a second device |
| Long compiles on Trainium | Timing has to run on hardware, because the NKI simulator "is not suitable for performance benchmarking." We expect long Neuron compiles; their length is unverified here. | Separate compile and measurement queues. Cache compiled artifacts keyed by the spec fingerprint. |

#### First optimization classes and targets

| Order | Class | Why here | Evidence |
|---|---|---|---|
| 1 | Kernel configuration tuning for each device: block sizes and stages in Triton, and configurations for fused MoE and attention | The kernel's semantics don't change, so correctness risk is low. Gains are large on new hardware, the tuned files are easy to upstream, and vLLM already ships the tuning scripts. | vLLM ships 408 tuned fused-MoE configuration files ([configs](https://github.com/vllm-project/vllm/tree/main/vllm/model_executor/layers/fused_moe/configs)). Hyperloom's largest merged gain, +314%, came from replacing an untuned Triton default on MI300X ([sglang#41071](https://github.com/sgl-project/sglang/pull/41071)). |
| 2 | Serving-flag and parallelism search: batching limits, chunked prefill, CUDA graph sizes, KV-cache dtype, TP and EP | No code changes. Only the accuracy gate is at risk. It tests the end-to-end path first. | vLLM's [auto_tune](https://github.com/vllm-project/vllm/tree/main/benchmarks/auto_tune) covers two flags. Hyperloom searches "serving flags, environment, framework source and kernels." |
| 3 | Swapping or fusing kernels on hot paths: attention, MoE gating, quantization | The largest potential gains, but also the largest risk of gaming and the widest gap between kernel and end-to-end gains | AMMO, Cursor, and the anti-gaming table above |
| 4 | Correctness fixes found as a side effect | The accuracy gate finds silent bugs. 28 of Hyperloom's 62 merged results are correctness fixes. | [Hyperloom](https://github.com/AMD-AGI/Hyperloom) |
| Later | Engine rewrites, cross-vendor porting, and formal verification built in house | The largest surface and the least evidence. Reuse Revolta or Volta for verification. | Section 4 landscape |

Targets:

1. **NVIDIA, with vLLM.** vLLM's checklist already demands end-to-end evidence, which makes its contributors and reviewers the natural first users.
    - Models: one dense 8B model and one MoE model, such as Qwen3-30B-A3B, on 1 to 4 GPUs.
    - Workloads: a chat trace, such as ShareGPT or BurstGPT through `vllm bench serve` (which also replays timed traces with `timed_trace`), and an agentic trace, such as InferenceX's agentic workload, which Hyperloom used in [sglang#50196](https://github.com/sgl-project/sglang/pull/50196).
2. **Trainium 2, with vllm-neuron and NxD Inference.** The same protocol, the same models, and the same traces. Start with NKI kernel configurations through nki-autotune and with serving flags. This shows that one protocol works across vendors, which no vendor harness offers.

#### The candidate, in summary

- **User and job.** Someone proposing a performance change to vLLM or SGLang, a person or an agent, and the reviewer who judges it. The job: "tell me, reproducibly, whether this change ships on my deployment, and how the measured gain compares with the predicted one."
- **Why existing tools fall short.**
    - Kernel benchmarks stop at the kernel.
    - Hyperloom is AMD-only and bundles its evaluator into its own harness.
    - AMMO is research code.
    - vLLM's checklist demands the evidence but gives contributors no tool to produce it.
- **Assets reused.**
    - Fingerprinted specs and provenance, and crash-safe, resumable runs.
    - Contract tests, which become conformance tests for each device backend.
    - Compose serving with GuideLLM bench gates. Keep GuideLLM next to `vllm bench serve`.
    - The no-network sandboxes, for compiling and statically checking untrusted candidate code.
    - The reward-hacking research, since kernel benchmarks get gamed the way rewards do.
- **New work.**
    - A Kubernetes data plane with device access. Fargate has no GPU, and whether `DockerSandbox` can pass through GPU or Neuron devices is unverified.
    - Engine integration.
    - The campaign control plane.
- **Risks.**
    - Hyperloom adds NVIDIA support.
    - vLLM turns its perf CI into a bot that gates candidates.
    - FlashInfer-Bench adds end-to-end measurement.
    - AWS extends its agent package to Trainium acceptance.
    - Engine churn makes integration a permanent cost.
    - Leaving RL means most of SwiftArena's annotation code goes unused.

## 5. Scoring and ranking

Scores run from 1 (worst) to 5 (best) and are our judgment. **Gap** means how
much of the gap no maintained tool covers. **Defensibility** means how hard it
is for a lab, a framework, or a vendor to make the work redundant. The total is
unweighted. A difference of one or two points is within the noise of the
judgment.

| Rank | Candidate | Evidence of pain | Gap uncovered | Fit with our assets | Feasibility | Defensibility | Time to first user value | Total |
|---|---|---|---|---|---|---|---|---|
| 1 | C3. Public audits and verified releases of open task sets (dataset and reports) | 5 | 4 | 4 | 4 | 2 | 5 | 24 |
| 2 | C2. Task-set audit tool | 5 | 3 | 5 | 3 | 3 | 3 | 22 |
| 3 | C1. Stay the course: reward trust for judges | 3 | 3 | 5 | 4 | 2 | 3 | 20 |
| 4 | C5. Rollout behavior diff across training steps | 3 | 3 | 3 | 4 | 1 | 4 | 18 |
| 5 | C4. Trainer conformance suite with known-answer tasks | 4 | 3 | 2 | 2 | 2 | 3 | 16 |
| 5 | C6. Acceptance gate for AI-proposed inference optimizations (NVIDIA, then Trainium 2). **Chosen.** | 4 | 2 | 3 | 3 | 1 | 3 | 16 |
| — | C6 as originally proposed: a multi-agent, multi-hardware platform with formal verification | 4 | 1 | 2 | 1 | 1 | 1 | 10 |

Why the scores differ:

- **Evidence of pain.**
    - C2 and C3 rest on a controlled study with held-out gains, 18 interviews, and lab reports.
    - C6 rests on AMMO, AutoTuneBench, KernelBench-Verified, and vLLM's own rules.
    - C1 rests on papers, but practitioners rarely file it.
    - C4 rests on silent-bug issues, many of which look AI-assisted.
    - C5 rests on inferred demand.
- **Gap uncovered.**
    - C6 is lowered by Hyperloom, AMMO, ServingStudio, FlashInfer-Bench, and AWS's package.
    - C2 is lowered by Harbor, `vf-validate`, `taskaudit`, and Boundary.
- **Fit.** C1 and C2 use every asset we have. C6 needs device access and engine integration that we don't have.
- **Feasibility.** C6 is feasible only in its narrow form, given the owner's hardware. The full vision would rebuild Hyperloom, AMMO, and Revolta at once.
- **Defensibility.** C6 sits next to vendors that have the hardware and the maintainers' trust. Its only moats are neutrality, a trusted protocol, and a record of public reports.

**What the scores mean for the chosen direction.** C6 scored low on gap and
defensibility. Feasibility of the full vision was low too. The build plan below
therefore starts with the narrow, neutral gate, keeps the control plane thin,
and makes public reports the first deliverable.

## 6. Decision, build plan, and the next experiment

The owner chose C6. This section is our recommendation on how to build it well.

### Build the gate first and keep the control plane thin

The gate is the product, and the campaign UI is a commodity. Build in this
order:

1. **An evaluator that runs from the command line.** It takes a candidate, a deployment, and a trace, and runs the stages in the anti-gaming table. It writes a fingerprinted report with the noise bar, the measured effect and its interval, the accuracy gate, and the predicted gain against the measured one. Run it on the owner's NVIDIA nodes before Kubernetes exists.
2. **A data plane on Kubernetes.** Every stage is a Job admitted by Kueue, on a tainted benchmark node pool.
3. **A thin control plane.** An API and a store for campaigns, candidates, and reports, plus a scheduler that turns a campaign into Jobs and enforces its budget.
4. **A UI** that lists campaigns and renders reports. Only after the reports are worth reading.
5. **Proposer plug-ins:** OpenEvolve and ShinkaEvolve as evaluator back-ends, and an HTTP endpoint for any agent. Our own agents come last, if ever, because they are the oversupplied part.

A proposed layout. This is opinion, informed by the components above:

| Plane | Component | Notes |
|---|---|---|
| Control | API and campaign store (Postgres) | Campaigns, candidates, specs with fingerprints, and reports. A campaign pre-registers its metric and minimum effect size. |
| Control | Campaign scheduler | Turns candidates into Jobs, enforces per-campaign device-hour budgets, and stops a campaign when the budget or a stopping rule hits. Kueue enforces quotas and fair sharing across campaigns. |
| Control | UI | Campaign list and report viewer. Starts read-only. |
| Data | Queue `build` (CPU only) | Applies the patch, builds the engine image, compiles, and runs static analysis, in a sandbox with no network |
| Data | Queue `kernel-<device>` | Correctness and anti-gaming checks, and microbenchmarks, on whole devices |
| Data | Queue `e2e-<device>` | Baseline and candidate interleaved in one pod on one node, the trace replayed, the accuracy gate, and a second-device confirmation |
| Data | Artifact store | Images, compiled artifacts keyed by fingerprint, traces, and raw timings |
| Node setup | DaemonSets owned by the platform | Device plugins, clock locking, and telemetry through DCGM or Neuron Monitor. Privileged work happens here, never in candidate pods. |

Candidate code is untrusted, agent-written code running on expensive hardware,
and labs have had agents escape training sandboxes
([OpenAI](https://openai.com/index/securing-our-frontier-model-training-environment/),
[HF](https://huggingface.co/blog/agent-intrusion-technical-timeline)). Candidate
pods therefore need these defaults:

- default-deny egress through a NetworkPolicy;
- no service account token;
- no host paths or privileged mode;
- a separate namespace from the control plane;
- weights mounted read-only.

The Compose stack's rule carries over: endpoints listen on the cluster network
only, with authentication on.

### What not to build

- **Agents of our own** before the gate has users.
- **A formal verifier.** Call Revolta or Volta where they apply.
- **A Helm-first, multi-vendor platform.** Two targets are enough to prove the protocol.
- **Volcano, KubeRay, or LeaderWorkerSet** until a target needs them.
- **More RL-track work.** That includes the R-track, the Lean pack, and the modality track. The RL findings above stay valid if the owner returns to RL, and task-set auditing is the opening to revisit.

### Confidence

- **Moderate, about 50%,** that a neutral acceptance gate for NVIDIA and Trainium 2 finds users before Hyperloom, vLLM, or AWS ships something equivalent.
- **High, about 80%,** that building the full platform first would duplicate maintained work, and that the gate is the part worth building.

### The single cheapest experiment

Produce three acceptance reports and show them to the people they are about.

1. **Pick three open vLLM "[Perf]" pull requests** that claim an end-to-end gain and fit the owner's NVIDIA GPUs. Include one tuned fused-MoE configuration and one kernel change.
2. **Run the gate by hand from the command line**, before any Kubernetes work:
    - correctness checks;
    - baseline and candidate interleaved on the same device, with CUDA graphs on;
    - a noise bar from at least ten baseline repeats;
    - a chat trace and an agentic trace;
    - greedy GSM8K;
    - the predicted gain against the measured one.
3. **Share the reports** with each PR's author and its reviewers. Ask whether the report changes the review and whether they would run the gate themselves.

**Decision rule, set before the reports run.**

- **Continue to the data plane** if at least one report materially corrects a claimed gain, by finding none, a smaller one, or a regression elsewhere, and at least one author or maintainer says they would use the gate.
- **Narrow further or stop** if the reports only confirm the PRs' own numbers and maintainers see no added value, or if Hyperloom announces NVIDIA support before the reports are out.
- **Then repeat** with Trainium 2 once it is available, on one vllm-neuron change.
