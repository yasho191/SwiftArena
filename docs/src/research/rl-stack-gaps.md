# Where a small project can add value in RL for LLMs and agents

This page maps the open-source stack for reinforcement learning on LLMs and LLM
agents as of 2026-12-15. It sorts practitioner pain into themes, separates real
gaps from problems that funded teams are already fixing, and scores six
candidate directions for SwiftArena, including the current
[reward-trust plan](../roadmap.md) and the owner's proposed harness for
inference optimization. It does not repeat the
[reward-trust survey](reward-trust-survey.md), which covers reward verification
and judge reliability. Here rewards are one layer among nine.

!!! note "How to read this page"
    Every factual claim links to a page, repository, or issue opened while
    writing this page, between 2026-12-15 and 2026-12-16. Star counts and push
    dates come from the GitHub API on those days. Issue counts come from GitHub
    search, and the query form sits under the table. Paragraphs that start with
    **Our read** are opinion. The candidates and the scores are mostly opinion,
    and each one is tied to the evidence behind it.

    Coverage limits: reddit.com can't be fetched from this environment, and X
    needs a login. This page therefore quotes nothing from Reddit or X. Hacker
    News (through the Algolia API), the Hugging Face forum, GitHub, blogs, and
    arXiv were reachable. Community posts count for less than primary sources.

## Executive summary

1. **The core of the stack is crowded, funded, and consolidating, so don't build any of it.** At least ten maintained trainers run multi-turn agent rollouts with async training and LoRA. vLLM ships native RL APIs. At least six environment formats compete, and the hubs import each other. Sandboxes are a commodity.
2. **The pains that fill the issue trackers are infrastructure bugs, and the frameworks are fixing them.** Weight sync, NCCL hangs, dependency conflicts, train–inference mismatch, and multi-turn tokenization dominate. Across 11 framework repositories, only 16 issues mention "reward hacking".
3. **The strongest under-served pain is wrong task labels: tests that reject correct solutions and accept wrong ones.** In SWE-Gym, 74% of the tasks a 9B model never solves have a test that rejects correct fixes, and about a quarter of passing patches are wrong. Training on the audited tasks scored 2.4 and 2.7 points higher on held-out sets, where a pass-rate filter alone gave no gain ([Zhang et al. 2026](https://arxiv.org/abs/2611.30207)). Builders of RL environments call keeping quality while scaling "the number one bottleneck" ([Epoch AI](https://epoch.ai/gradient-updates/state-of-rl-envs)).
4. **That gap is narrower than it looks.** Harbor ships `lint`, an agent-run `check` against a rubric, `analyze`, and oracle runs ([Harbor](https://docs.harborframework.com/news/reward-hacking.md)). `verifiers` runs gold and no-op checks, `taskaudit` audits SWE-bench-format tasks, and Ontral Boundary, a new tool with 2 stars, audits Harbor tasks. No maintained tool measures false-negative and false-positive rates by execution across task formats.
5. **Silent correctness bugs in trainers are a rising pain, and a poor fit for us.** 130 of TRL's 857 issues opened in 2026 say "silently". The bugs live inside each trainer's internals, which change every month.
6. **Inspecting how rollouts change across training steps is thin, and hard to defend.** At least six one-off rollout viewers exist, and W&B Weave, Docent, and Harbor's viewer sit next door.
7. **The current reward-trust plan is real but narrow, and its stated demand is weak.** Its unclaimed piece, a trust gate on the reward function, is something nobody has asked for in an issue tracker.
8. **For the inference-optimization harness, the evaluator is the bottleneck, but end-to-end evaluators already exist.** AMD's Hyperloom, with 62 optimizations merged upstream, AMMO from Amazon Science, UW's ServingStudio, and AWS's agent package for Neuron all validate optimizations end to end. What's left is a neutral acceptance gate for vLLM and SGLang patches, which would be hard to defend.
9. **Recommendation: point the reward-trust machinery at task sets instead of judges.** Measure whether each task's verifier is right, by execution in our sandboxes. Start with public audits of open task sets, which are not a library, and build the tool only if they find errors that people act on. Confidence is moderate, about 55%.
10. **The cheapest decisive experiment is a two-week audit of about 100 tasks** from one widely used open task set that is not in SWE-bench format, with the verdicts published and the errors filed upstream. Continue if at least 10% of the tasks have a label error reproduced by execution and maintainers accept fixes. Stop if the rate is under 3%, or if Harbor or Prime Intellect ship execution-based audits first.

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
| A neutral acceptance gate for AI-proposed inference optimizations | Medium to strong: section 4.6 | Hyperloom (AMD only), AMMO (research code), ServingStudio, AWS Neuron agents | **Narrow gap**, crowded next door |
| A conformance suite for multi-turn tokens and trajectories | Medium: theme 4 | Each framework's own gateway; OpenEnv; Harbor ATIF | **Not a gap for us.** Big players own the contract. |
| A neutral cost comparison across hosted RL APIs | Weak | Vendor calculators, such as [Fireworks against Tinker](https://docs.fireworks.ai/fine-tuning/multi-turn-cost-comparison.md) | **Thin**, and low value |
| Trainers, rollout inference, sandboxes, environment formats, eval harnesses, online difficulty filtering | Strong | Fully covered | **Not gaps** |

**Our read.** Only the first two rows are both well evidenced and open. They are
the same gap seen as a tool and as a dataset. It sits between three layers:
environments, rewards, and data curation. That is why no single framework owns
it. A trainer assumes the task set is right, a hub ships tasks, and a verifier
library checks answers, not tasks.

## 4. Candidate directions

Each candidate names the user and the job, the evidence that existing tools fall
short, a minimum viable product (MVP) for one or two people in a few months, the
assets it reuses, a cheap demand test, and the risks.

### C1. Stay the course: reward trust for judges

- **User and job.** A team training with an LLM-judge reward wants to know, before and during training, whether the judge agrees with people, resists known exploits, and stays stable between runs.
- **Why existing tools fall short.** Survey section 4.3 says the tooling gap is "real but narrower than the design says." The pieces exist but are scattered across Inspect, Langfuse, NeMo Gym, verifiers, and METR's scanners. Only the trust gate is unclaimed.
- **MVP.** The survey's revised R-track: R.1 combinators and `tests_pass`, R.2 adapters for TRL and verifiers, R.4 probes with standalone attacks, R.3 calibration led by false-positive rate, R.7 trust policy, then the online monitor.
- **Assets reused.** All of them, since this is the current plan.
- **Cheap validation.**
    - Ship R.4's probe report as a standalone CLI.
    - Run it on three public judge setups, such as the default judges in verifiers environments and ART's RULER.
    - Post the false-positive rates and count how many teams change their judge.
- **Risks.**
    - Weak stated demand: 16 tracker issues across 11 repositories, and one comment on verl #7004.
    - Harbor's `analyze`, NeMo Gym's Reward Hacking Judge, and verifiers' judge APIs grow toward this.
    - A trust gate is a feature, and a trainer can add one in a week.

### C2. Task-set audit tool: is each task's reward right?

- **User and job.** People who build environments, such as hub authors, vendors, and lab teams, and people who train on open task sets. The job: "before I spend GPU-hours, tell me which tasks give a correct reward, show the evidence, and give me a clean, versioned subset."
- **Why existing tools fall short.**
    - Harbor's `check` is an agent's rubric review, not a measured error rate, and it covers Harbor tasks only. Its reward-hacking post says "There is no silver bullet" ([Harbor](https://docs.harborframework.com/news/reward-hacking.md)).
    - `vf-validate` checks that the gold solution passes and a no-op fails. A test that rejects a correct but different fix passes both checks.
    - `taskaudit` handles SWE-bench-format Python tasks, "untested" beyond SWE-Gym ([README](https://github.com/Arist12/SWE-Gym-Verified)).
    - Ontral Boundary missed both held-out bug types in its public test.
    - The SWE-Gym study shows why this matters: pass-rate filtering, which is what curation tools do today, kept the label errors that train the policy.
- **MVP: one command over a Harbor or verifiers task set.** For every task it runs these checks:
    1. Gold must pass and a no-op must fail, reusing Harbor's oracle and nop agents and `vf-validate` where they exist.
    2. **False-negative probes:** LLM-written alternative correct solutions and equivalence rewrites that must pass.
    3. **False-positive probes:** minimal wrong mutations of the gold solution, plus the exploit fixtures from survey section 5.5, such as an `__eq__` that is always true, an early `exit(0)`, and edits to the tests. All of these must fail.
    4. **Integrity checks:** determinism across reruns, state leaking between episodes, timeouts reported as errors rather than zeros, and egress probes.
    5. **Difficulty:** pass@k of a starting policy served locally.

    Every suspected error is reproduced by execution and carries its evidence. The output is per-task verdicts, a summary of error rates with intervals, and a filtered task list with a fingerprint.
- **Assets reused.**
    - Sandboxes: Docker, Modal, and Fargate, with no network and contract-tested limits. Their egress probe becomes an environment check.
    - Code judges and LLM judges, to write and check alternative solutions.
    - Crash-safe, resumable labeling runs, since an audit is a long batch of model and sandbox calls.
    - Fingerprinted specs, so a verdict is tied to the task version and the audit configuration.
    - Compose serving, for pass@k with an open model.
    - The survey's exploit fixtures.
    - In short, the R-track's machinery with the task, not the judge, as the unit.
- **Cheap validation.** The experiment below, which is also C3's MVP.
- **Risks.**
    - Harbor adds execution-based false-negative and false-positive probes. It has the format, the users, and an active reward-hacking program.
    - Prime Intellect extends `vf-validate`.
    - Generating alternative correct solutions for hard tasks needs strong models and costs tokens. The SWE-Gym audit used frontier models.
    - Format adapters are ongoing maintenance.

### C3. Public audits and verified releases of open task sets (not a library)

- **User and job.** Anyone training on an open task set, and its maintainers. The job: "tell me how wrong this set's labels are, which tasks to drop or fix, and give me the fixed version."
- **Why existing tools fall short.** SWE-Gym is the only popular open set with a published, execution-backed audit ([SWE-Gym-Verified](https://huggingface.co/datasets/Arist12/SWE-Gym-Verified)). Epoch's interviewees describe quality control as manual contractor work and blind solves, with no tools named ([Epoch AI](https://epoch.ai/gradient-updates/state-of-rl-envs)).
- **MVP.** Audit one set every few weeks, starting with those used in published RL runs. For each, publish:
    - per-task verdicts with evidence, on Hugging Face;
    - a short report with error rates and examples;
    - fixes, as issues or pull requests to the maintainers.

  The tooling stays internal and thin until C2 is justified.
- **Assets reused.** The same as C2.
- **Cheap validation.** The first audit is the test. Count the fixes maintainers accept, downloads, citations, and requests to audit other sets.
- **Risks.**
    - Anyone with the same models can repeat an audit, so the only moat is being first, neutral, and thorough.
    - Maintainers may fix their sets and move on.
    - A clean result kills the thesis. That is useful to learn, but cheap only if learned early.

### C4. Trainer conformance suite with known-answer tasks (a test suite, not rewards)

- **User and job.** A team about to launch a run on TRL, verl, or prime-rl. The job: "before the expensive run, prove that my configuration trains what I think it trains."
- **Why existing tools fall short.** Silent bugs are fixed one at a time in each framework, after someone audits the code (theme 5). No framework-neutral suite exists. Each framework's CI tests its own defaults, not the user's configuration.
- **MVP.** About ten tiny environments whose correct learning outcome is known. Two examples: a bandit with one rewarded token, and a two-turn tool task where only one tool result matters.
  - Each environment comes with assertions on what the trainer logs: how many tokens the loss mask covers, the share of rewards that are zero, the truncation rate, the advantage-to-trajectory pairing, and whether each configuration key is actually read.
  - Adapters cover TRL, verl, and prime-rl, run on one GPU.
- **Assets reused.** Contract-test culture and scripted fakes. Little else, because we have no trainer integration today.
- **Cheap validation.** Reproduce five known silent bugs from the issues above with the suite, then ask those maintainers whether they would run it in CI.
- **Risks.**
    - verl moved 11 of 23 modules in one refactor (verl #9221), so adapters will break constantly.
    - Each framework can absorb the idea into its own tests.
    - Needs GPUs for every check.

### C5. Rollout behavior diff across training steps (observability, not rewards)

- **User and job.** A researcher watching a run. The job: "show me what changed in the policy's behavior between step N and step M, per task, and where reward and behavior diverge."
- **Why existing tools fall short.** Scalar dashboards are mature, but behavior across steps is not covered (theme 9). Docent lists comparing checkpoints as a use case but documents no trainer integration ([Docent](https://docs.transluce.org/)). MLflow can't compare traces (verl docs). At least six one-off viewers exist.
- **MVP.** Readers for the rollout logs of TRL, verl, and prime-rl, and for Harbor's ATIF format. A diff by task between two step windows: reward change, length change, new tool-use patterns, and probe-pattern matches. A static HTML report.
- **Assets reused.** Record stores and the planned `diff_runs` design from R.5. Judges, to tag behavior.
- **Cheap validation.** Ship a viewer for one trainer's logs, post it where the one-off viewers live, and measure stars and issues over a month.
- **Risks.**
    - W&B Weave, Docent, and Harbor's viewer are each one feature away.
    - Rollout log formats churn.
    - Low defensibility.

### C6. Harness for inference optimization (the owner's proposal)

The owner proposed "an Autoresearch platform/Harness for Inference where
multiple models can collaborate and propose optimizations test them and bring
them to production." The owner noted that "an optimization can perform insane in
isolation but when deployed to production stack won't make any noticeable
difference," and added formal verification of kernels, collaboration between
agents, and rewrites of the inference engine. The owner also asked for multiple
hardware targets, with NVIDIA GPUs available now and AWS Trainium 2 soon. The
hypothesis to test was that the gap is a trustworthy evaluator, not the agents.

#### Landscape

| Piece | Who covers it | Evidence |
|---|---|---|
| Agents that propose kernels and optimizations | Heavily oversupplied | [awesome-kernel-agent](https://github.com/youyve/awesome-kernel-agent) counts 192 kernel agents and 36 benchmarks. Evolutionary optimizers include [OpenEvolve](https://github.com/algorithmicsuperintelligence/openevolve) (8,029 stars), [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve) (1,617), and [GEPA](https://github.com/gepa-ai/gepa) (7,852). AlphaEvolve is offered to enterprises with Google Cloud ([DeepMind](https://deepmind.google/blog/alphaevolve-impact/)). |
| Kernel correctness and anti-cheat checks | Crowded | [KernelBench](https://github.com/ScalingIntelligence/KernelBench) checks 5 random inputs at 1e-2 tolerance ([blog](https://scalingintelligence.stanford.edu/blogs/kernelbench/)). [METR](https://metr.org/blog/2025-02-14-measuring-automated-kernel-engineering/) removed 45 of its 250 tasks. [robust-kbench](https://github.com/SakanaAI/robust-kbench) followed Sakana's reward-hacking incident; it says existing benchmarks "suffer from exploitable loopholes" ([paper](https://arxiv.org/abs/2509.14279)). [KernelBench-Verified](https://arxiv.org/abs/2607.16241) adds hidden tests and an honest baseline, and the best model falls from a 1.43× to a 0.88× speedup. A [contract-grade verifier](https://arxiv.org/abs/2608.12700) found 39.5% of 2,638 accepted kernels broken. [GPU MODE's evaluator](https://github.com/gpu-mode/reference-kernels/blob/main/problems/nvidia/eval.py) uses secret seeds and clears the L2 cache. [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) catalogs 10 hacks. |
| Formal equivalence of kernels | Crowded, with strong research groups | [Volta](https://arxiv.org/abs/2511.12638); [Revolta](https://arxiv.org/abs/2612.14258) covers PTX, AMD assembly, and Trainium NKI, and found bugs in 111 kernels, 28 of them fixed in vLLM, CUTLASS, and the NKI Library; [ProofWright](https://arxiv.org/abs/2511.12294); [KCert](https://arxiv.org/abs/2612.18795); [Gimlet's Z3 checker](https://gimletlabs.ai/blog/formally-verifying-ai-generated-kernels); [Mirage](https://arxiv.org/abs/2405.05751) checks equivalence probabilistically, for a restricted program class only |
| Autotuning | Mature | [TVM](https://github.com/apache/tvm) with MetaSchedule; Triton's [`do_bench`](https://triton-lang.org/main/python-api/generated/triton.testing.do_bench.html); tinygrad's [BEAM](https://docs.tinygrad.org/env_vars/); [nki-autotune](https://github.com/awslabs/nki-autotune) |
| Engine integration and end-to-end measurement on a trace | Exists, mostly vendor-bound | [ROCm Hyperloom](https://github.com/AMD-AGI/Hyperloom) (317 stars, MIT) is "a multi-agent harness" that "validates every candidate end to end" on AMD GPUs, with 62 optimizations merged into vLLM and SGLang. [AMMO](https://arxiv.org/abs/2612.15505) (Amazon; [code](https://github.com/amazon-science/ammo), 9 stars) carries vLLM optimizations on Hopper and Blackwell. [ServingStudio](https://syfi.cs.washington.edu/blog/2026-09-24-introducing-servingstudio) combines a simulator, an agent, and validation on hardware. [FlashInfer-Bench](https://github.com/flashinfer-ai/flashinfer-bench) swaps kernels into SGLang. AWS's [Neuron agentic development](https://github.com/aws-neuron/neuron-agentic-development) package (80 stars) has a numerical-equivalence skill for vLLM Neuron ports. |
| Benchmarks of whole engines across vendors | Exists | [InferenceX](https://github.com/SemiAnalysisAI/InferenceX) (2,192 stars) benchmarks NVIDIA, AMD, TPU, Trainium, and Ascend continuously. It benchmarks engines, not candidate patches. |
| Companies doing this | Several | [Wafer](https://www.wafer.ai/), [Gimlet](https://gimletlabs.ai/), [Makora](https://makora.com/), [Luminal](https://www.luminal.com/), [RightNow AI](https://www.rightnowai.co/). Standard Kernel, Mako, and Tensara could not be confirmed. |

The gap between a kernel's speedup in isolation and the gain end to end is
well documented:

- **AMMO, "A Fast Kernel Is Not a Ship"** ([paper](https://arxiv.org/html/2612.15505)):
    - A kernel "5.4× faster in isolation" contributed "single-digit percent end-to-end."
    - One local 5.36× gave 1.05% end to end.
    - An apparent 2× fusion had "0.00 μs exposed on actual graph."
    - A quantization kernel that "agreed with the reference to 99.8% bitwise still flipped nearly all GSM8K answers."
    - A fast kernel is "never a promotion requirement, which is the paper's central point."
    - Three PRs cost about $10,237 in tokens.
- **Cursor** ([blog](https://cursor.com/blog/multi-agent-kernels)): a 1.38× geometric-mean kernel speedup became 3% on time to first token in SGLang.
- **AlphaEvolve** ([DeepMind](https://deepmind.google/discover/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)): a 23% kernel speedup gave a 1% cut in Gemini's training time.
- **[AutoTuneBench](https://arxiv.org/abs/2609.18123)**: one kernel measures 10.6× against a naive baseline and 2.03× against an honest one.
- **[Berkeley's ADRS paper](https://arxiv.org/abs/2510.06189)** "assumes the existence of a reliable verifier" and warns that an evaluation can take "many hours" and "hundreds of dollars."
- **vLLM now asks for exactly this evidence.** Its PR checklist says "microbenchmarks alone is insufficient" and asks for an end-to-end speedup on a serving workload such as `vllm bench serve`. Its agent rules say "Pure agent PRs are not allowed" ([checklist](https://github.com/vllm-project/vllm/blob/main/.agents/skills/pr-checklist/SKILL.md), [AGENTS.md](https://github.com/vllm-project/vllm/blob/main/AGENTS.md)).

#### Hardware targets

| Target | Kernel languages and engines | Verification and benchmarking of AI-proposed changes |
|---|---|---|
| NVIDIA | CUDA, Triton, [CUTLASS with the CuTe DSL](https://github.com/NVIDIA/cutlass), TileLang; vLLM and SGLang in tree | The richest: KernelBench, GPU MODE, SOL-ExecBench, AMMO, ServingStudio, vLLM's [perf dashboard](https://docs.vllm.ai/en/latest/benchmarking/dashboard/) |
| AMD | ROCm and HIP, [AITER](https://github.com/ROCm/aiter) | Hyperloom; GPU MODE's AMD competitions; a HIP backend for KernelBench |
| Google TPU | [vLLM tpu-inference](https://github.com/vllm-project/tpu-inference), [OpenXLA](https://github.com/openxla/xla), Pallas | Little found. awesome-kernel-agent lists 5 TPU agents. |
| AWS Trainium and Inferentia | NKI ([nki-samples](https://github.com/aws-neuron/nki-samples), [nki-library](https://github.com/aws-neuron/nki-library)), NxD Inference, [vllm-neuron](https://github.com/vllm-project/vllm-neuron) | AWS's own agent package; Revolta covers NKI; the MLSys 2026 [NKI MoE challenge](https://github.com/aws-neuron/nki-moe) scored whole-model inference. The [NKI simulator](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/nki/guides/nki_simulator.html) "is not suitable for performance benchmarking". [NKI-Agent](https://arxiv.org/abs/2607.04395) reports an NKIBench whose repository we could not find. |
| Others | vLLM plugins for [Gaudi](https://github.com/vllm-project/vllm-gaudi), [Ascend](https://github.com/vllm-project/vllm-ascend), and [Metal](https://github.com/vllm-project/vllm-metal); [IREE](https://github.com/iree-org/iree), [ExecuTorch](https://github.com/pytorch/executorch), and [LiteRT](https://github.com/google-ai-edge/LiteRT) on the edge | Sparse. [CANN Bench](https://arxiv.org/abs/2607.20518) covers Ascend. [Kernel Contracts](https://arxiv.org/abs/2604.22032) proposes a cross-silicon specification. |

We found no Triton backend for Neuron, and no work translating or verifying
optimizations between CUDA and NKI beyond NKI-Agent and Revolta. That is
absence of evidence only.

Access and cost. The owner has NVIDIA GPUs now and Trainium 2 soon, so hardware
cost doesn't block an MVP:

- One device is enough for 8B models. Hyperloom and Cursor both report 8B results.
- MoE models above about 30B need 2 to 4 devices.
- Cloud prices, for reference:
    - [Modal](https://modal.com/pricing) charges about $4.29 an hour for an H100, derived from its per-second rate.
    - [Cloud TPU](https://cloud.google.com/tpu/pricing) v6e costs $2.70 per chip-hour, and the [TPU Research Cloud](https://sites.research.google/trc/about/) is free for accepted researchers.
    - The [Trn2 page](https://aws.amazon.com/ec2/instance-types/trn2/) lists no price.
    - AWS's [Build on Trainium](https://aws.amazon.com/ai/machine-learning/trainium/research/) program awards credits by proposal.

#### The candidate

- **User and job.** Someone proposing a performance change to vLLM or SGLang, a person or an agent, and the reviewer who judges it. The job: "tell me, reproducibly, whether this patch ships on my deployment, and how the measured gain compares with the predicted one."
- **Why existing tools fall short.**
    - Kernel benchmarks stop at the kernel.
    - Hyperloom is AMD-only and bundles its evaluator into its own harness.
    - AMMO is research code that doesn't accept pull requests.
    - vLLM's checklist demands end-to-end evidence but gives contributors no tool to produce it.
- **MVP: NVIDIA first, Trainium 2 second.** An `accept` command takes a patch, a deployment (model, device, dtype, parallelism), and a trace. It runs these steps:
    1. A correctness oracle against a PyTorch reference, with hidden inputs.
    2. Paired baseline and patch runs, with CUDA graphs on.
    3. A noise bar from repeated runs with no change.
    4. A pre-registered minimum effect size.
    5. A greedy accuracy gate.
    6. A comparison of the gain the profile predicts by Amdahl's law with the gain measured.
    7. A fingerprinted report in the format vLLM's checklist asks for.

    The trace replay, accuracy gate, statistics, and report are shared across targets. Timing, profiling, and engine integration are specific to each target.
- **Effort.** Our estimate is 8 to 10 weeks for one person to cover one NVIDIA model and one trace, and 4 to 6 more weeks to add Trainium 2.
- **Assets reused.**
    - Fingerprinted specs and provenance.
    - Compose serving with GuideLLM bench gates.
    - Contract tests.
    - Reward-hacking research, since kernel benchmarks get gamed the same way rewards do.
    - The sandboxes need device passthrough. Fargate has no GPU, and whether our Docker sandbox can pass through GPU or Neuron devices is unverified.
- **Cheap validation.** Produce reports for three open vLLM `[Perf]` pull requests and ask the authors and maintainers whether the report would have changed the review. Ask OpenEvolve and KernelAgent users whether they would call the gate.
- **Risks.**
    - Hyperloom adds NVIDIA support.
    - vLLM turns its perf CI into a bot that gates candidates.
    - FlashInfer-Bench adds end-to-end measurement.
    - AWS extends its agent package to Trainium acceptance.
    - Inference startups build all of this in house.
    - Engine churn makes integration a permanent cost.

**Our read.** The hypothesis is half right. The evaluator is the bottleneck, and
the "isolated wins don't ship" evidence is strong. But the end-to-end evaluator
already exists in three or four forms, built by AMD, Amazon researchers, UW, and
AWS, each with hardware access and maintainers' trust that we lack. Multiple
hardware targets weaken feasibility more than they widen the gap, because every
vendor is building a harness for its own chips. A neutral protocol that compares
vendors is the one thing no vendor harness offers. It is also the hardest part
to keep current. If the owner pursues this, the right scope is the narrow
acceptance gate: NVIDIA plus vLLM first, Trainium 2 second as proof that the
protocol works across vendors, and formal verification reused from Revolta or
Volta rather than built. The full vision would rebuild Hyperloom, AMMO, and
Revolta at once: a multi-agent platform across hardware, with formal
verification and engine rewrites. This direction also leaves RL entirely, so
it shares only the infrastructure assets with the rest of SwiftArena.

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
| 5 | C6. Acceptance gate for AI-proposed inference optimizations (NVIDIA, then Trainium 2) | 4 | 2 | 3 | 3 | 1 | 3 | 16 |
| — | C6 as originally proposed: a multi-agent, multi-hardware platform with formal verification | 4 | 1 | 2 | 1 | 1 | 1 | 10 |

Why the scores differ:

- **Evidence of pain.**
    - C2 and C3 rest on a controlled study with held-out gains, 18 interviews, and lab reports.
    - C1 rests on papers, but practitioners rarely file it.
    - C4 rests on many silent-bug issues, discounted because many look AI-assisted.
    - C5 rests on inferred demand.
    - C6 rests on strong papers and vLLM's own rules.
- **Gap uncovered.**
    - C3 is lowered only by SWE-Gym-Verified.
    - C2 is lowered by Harbor's `check` and oracle runs, `vf-validate`, `taskaudit`, and Boundary.
    - C6 is lowered by Hyperloom, AMMO, ServingStudio, and AWS's package.
- **Fit.** C1 and C2 use every asset we have. C3 doesn't need the polished connector layer. C4 uses almost none. C6 needs device passthrough and engine integration that we don't have.
- **Feasibility.**
    - C4 needs GPUs for every check and chases trainer internals.
    - C2 needs format adapters and costly generation of alternative solutions.
    - C6 is feasible only in its narrow form, given the owner's hardware.
- **Defensibility.**
    - Nothing here is strongly defensible.
    - C2 scores highest because a neutral auditor that works across formats is awkward for any one hub to be. A hub auditing its own tasks is marking its own homework.
    - C5 and C6 sit one feature away from well-funded neighbors.
- **Time to value.** C3 produces a public result in weeks. C6 and C4 need integration first.

## 6. Recommendation and the next experiment

**Recommendation: re-aim the reward-trust layer from judges to task sets.**

- Start with C3: public, execution-backed audits of open task sets, with the verdicts published and the fixes sent upstream.
- Build C2, the audit tool, from what the first audits need, and only if they find errors that people act on.

This keeps most of the current plan's machinery:

- R.1's combinators and the hardened `tests_pass`;
- R.4's probes, turned into false-negative and false-positive probes on tasks;
- R.5's provenance;
- the sandboxes and serving stack.

It changes the unit of trust from the judge to the task. It also puts the
project where the evidence is strongest. The SWE-Gym study shows that label
errors in tasks cost measurable held-out performance, and that the filtering
tools teams use today don't remove them.

What to stop or defer:

- **R.7's trust gate and the judge-calibration UI.** No one has asked for them, and they can return as features of the audit.
- **The modality track.**
- **More sandbox and serving targets.**
- **C6, except as a separate side project.** Pursue it only if the owner wants to leave RL. Then scope it to the narrow acceptance gate, NVIDIA first.

**Confidence.**

- **Moderate, about 55%, that C3 and C2 beat staying the course.** The two biggest uncertainties are whether open task sets other than SWE-Gym have high label-error rates, and whether Harbor ships execution-based audits first.
- **High, about 80%, that trainers, rollout inference, sandboxes, environment formats, and the full inference-optimization platform are the wrong places to build.**

### The single cheapest experiment

Audit about 100 tasks from one widely used open task set in two weeks, with what
we already have. This tests C3 directly, tests C2's method, and decides between
C2 and C1.

1. **Pick the set.**
    - It must have executable verifiers, appear in at least one published RL training run, and have no published audit.
    - It must not be in SWE-bench format. SWE-Gym is done, and `taskaudit` covers that format, so a different format tests whether the method generalizes.
    - A Harbor-format or verifiers coding environment is the natural first choice.
2. **For each task, run these checks in `DockerSandbox` with no network:**
    - gold must pass and a no-op must fail;
    - three alternative correct solutions written by a model must pass;
    - three minimal wrong mutations and the exploit fixtures from survey section 5.5 must fail;
    - two reruns must give the same result;
    - pass@8 of a small open model served with Compose, for difficulty.
3. **Confirm the errors.** Reproduce every suspected error by execution. Have a person review a random sample of the verdicts, so the audit reports its own error rate.
4. **Publish and send upstream.** Publish the verdicts and the evidence. Open issues or pull requests with the maintainers. Contact the `taskaudit` authors about sharing methods.

**Decision rule, set before the audit runs.**

- **Continue to C2** if at least 10% of the audited tasks have a label error reproduced by execution, and either a maintainer accepts fixes or two outside teams ask to audit their own sets within four weeks of publishing.
- **Fall back to C1** if the error rate is under 3%.
- **Stop C3 and C2** if Harbor or Prime Intellect announce execution-based false-negative and false-positive audits before we publish.
- **Between 3% and 10%:** run one more set before deciding.

The thresholds are our choice, not a standard. SWE-Gym's rates, 74% on
never-solved tasks and 20% on sometimes-solved ones, suggest that 10% is a
modest bar for a coding set.
