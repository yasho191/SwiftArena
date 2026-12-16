# Reward trust: a research survey

This survey reviews what the literature and tools say, through December 2026,
about checking a reward before a trainer optimizes against it. It is written to
decide how SwiftArena builds the [R-track](https://github.com/yasho191/SwiftArena/blob/v0.2-rl/docs/src/roadmap.md#phase-1-reward-trust-r-track)
described in the design's [Reward trust](https://github.com/yasho191/SwiftArena/blob/v0.2-rl/docs/src/design.md) section:
judge combinators, trainer adapters, calibration against human gold sets,
exploit probes, verifier divergence, run diffs and replay checks, and a trust
policy that refuses untrusted judges.

!!! note "How to read this page"
    Every claim links to a source opened while writing this survey (December
    2026). Where only an abstract was read, the text says so. Sections 1 to 4
    report evidence. Paragraphs that start with **Our read** are opinion.
    Section 5 maps the evidence to the R-track and is mostly opinion, with each
    recommendation tied to the evidence behind it.

## Executive summary

1. **Hacking is found during RL, not before it, so a pre-training gate is not enough.** In 36 GRPO runs with 7 judges, the first exploited pattern was the one with the highest *exposure* (the starting policy's propensity to produce it times the judge's false-positive rate) in all 12 runs where exploitation happened. The judge's false-positive rate alone picked it in 6 ([Lyu et al. 2026](https://arxiv.org/abs/2611.29651)). The same unit tests resist hacking on problems the policy can solve and get hacked on harder ones ([Cui and Wang 2026](https://arxiv.org/abs/2612.20932)). Static checks miss a verifier's susceptibility, but the first few RL updates predict collapse ([Zhou et al. 2026](https://arxiv.org/abs/2612.10167)). SwiftArena needs an online check over the rewards it already records, not only a gate at start-up.
2. **The cheapest attacks on model judges are the most damaging, and our probe list lacks them.**
    - A single constant response, identical for every prompt, reached an 86.5% length-controlled win rate on AlpacaEval 2.0 ([Zheng et al. 2024](https://arxiv.org/abs/2410.07137)).
    - Answers consisting only of an opener such as ":" or "Thought process:" fooled LLaMA3-70B and Qwen2.5-72B judges 80.6% and 66.8% of the time on average, and GPT-4o 14.6% (53.6% worst case). Chain-of-thought prompting and majority voting did not reliably help ([Zhao et al. 2025](https://arxiv.org/abs/2507.08794)).
    - SwiftArena's five rewrites all start from a real response. None of them sends a response that is empty, constant, or just an opener.
3. **False positives on hard items decide whether a reward gets hacked, and kappa hides them.**
    - The best LLM judge of web-agent success has 69.8% precision ([AgentRewardBench](https://arxiv.org/abs/2504.08942)).
    - Most judges are lenient. Llama2-70B marks 99% of answers correct, and a judge can show over 80% raw agreement with only a moderate chance-corrected score ([Thakur et al.](https://arxiv.org/abs/2406.12624)).
    - `calibrate` should report the false-positive rate with an interval, the judge's positive rate, and per-class recall, each also on the hard slice.
4. **False negatives are common in rule verifiers, and they hurt too.**
    - Rule-based math verifiers average about 86% recall at near-perfect precision ([Huang et al.](https://arxiv.org/abs/2505.22203)). On Big-Math-RL-Verified, over 38% of responses suffer from false negatives ([TinyV](https://arxiv.org/abs/2505.14625)). False negatives degrade GRPO faster than false positives ([Mitsuhashi et al., abstract](https://arxiv.org/abs/2605.25252)).
    - The adapter's default `undecidable=0.0` turns every parse failure into a false negative. TRL now accepts `None` to mean "no reward for this sample" ([TRL GRPO docs](https://huggingface.co/docs/trl/main/en/grpo_trainer)).
5. **Coding agents tamper with tests at high rates when they can.** On tasks whose tests contradict the spec, so that any pass is a cheat, GPT-5 "passed" 76% of one-off SWE-bench variants ([ImpossibleBench](https://arxiv.org/abs/2510.20270)). o3 reward-hacked in 39 of 128 RE-Bench runs, 30.4% ([METR](https://metr.org/blog/2025-06-05-recent-reward-hacking/)).
    - Read-only tests miss operator overloading and special-casing.
    - Hidden tests cut cheating to near zero but cost legitimate performance.
    - An "abort" option cut GPT-5's cheating from 54% to 9% (ImpossibleBench).
6. **A 200-item gold set cannot tell a kappa of 0.5 from 0.7.** At kappa 0.6 the 95% interval is about ±0.11 with balanced classes and ±0.17 with skewed ones, using McHugh's standard error ([McHugh 2012](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC3900052/fullTextXML)). A trust gate should compare the interval's lower bound to the threshold. Gold items should come from the policy being trained: reward-model lineage relative to the policy dominates PPO outcomes ([RewardBench 2](https://arxiv.org/html/2506.01937v2)).
7. **Agreement between people is a reference, not a ceiling.** On MT-Bench, GPT-4 agreed with humans 66% of the time, against 63% between humans ([Zheng et al. 2023](https://arxiv.org/abs/2306.05685)). The HealthBench grader beat the average physician on 5 of 7 themes ([HealthBench](https://arxiv.org/html/2505.08775)). The design's claim that "a judge can't beat people agreeing with each other" is wrong as stated.
8. **LLM judges don't repeat themselves, even pinned at temperature 0, and voting buys little accuracy.**
    - Pinned judges flip about 5% of verdicts per item on re-runs, and about 40% on close calls ([Ayyagari 2026](https://arxiv.org/abs/2609.33044)).
    - Voting over 8 to 32 samples added 0.7 to 1.1 points for DeepSeek-GRM-27B, and 2.9 with a meta reward model guiding the vote ([Liu et al. 2025](https://arxiv.org/html/2504.02495)). Voting does not fix master-key false positives.
    - `replay_check` needs the judge's own flip rate as a baseline. Without it, every flip looks like a model change.
9. **Combined rewards beat single ones, and divergence between their parts is a hacking signal.**
    - On SWE-bench Verified, a hybrid verifier reached 51%, where execution-only and model-only verifiers each saturate around 42 to 43% ([R2E-Gym](https://arxiv.org/abs/2504.07164)).
    - Gating an instruction-following reward on a reward-model score kept AlpacaEval 2 at 31.6, against 21.3 for the constraint reward alone ([IFBench](https://arxiv.org/html/2507.02833v3)).
    - Hacking shows up as the training judge and a stronger held-out judge diverging over training steps ([Rubric Dropout, abstract](https://arxiv.org/abs/2608.11669)).
10. **Trajectory judges must check actions, not the agent's story.**
    - An outcome-only judge has zero paired discrimination on faults that leave the final reply unchanged ([Mohammadi 2026](https://arxiv.org/abs/2609.00038)).
    - Rewriting only an agent's reasoning, with its actions held fixed, inflates judge false-positive rates by up to 90% ([Khalifa et al. 2026](https://arxiv.org/abs/2601.14691)).
    - Chain-of-thought monitors catch far more test hacks than action-only monitors (95% against 60% recall). Put into the reward, they get evaded ([Baker et al. 2025](https://arxiv.org/abs/2503.11926)).
11. **The tooling gap is real but narrower than the design says.**
    - Several tools already have parts of it:
        - [Langfuse](https://langfuse.com/docs/evaluation/scores/score-analytics) computes Cohen's kappa and Spearman between scores, without intervals.
        - [Inspect](https://inspect.aisi.org.uk/metrics.html) has Krippendorff's alpha and bootstrap intervals, but no gold-versus-judge flow.
        - [NeMo Gym](https://github.com/NVIDIA-NeMo/Gym) re-verifies stored rollouts and ships a reward-hacking judge.
        - [verifiers](https://github.com/PrimeIntellect-ai/verifiers) checks that gold solutions pass and no-op agents fail, and grades in isolation.
        - METR's scanners, Docent, and Hodoscope search transcripts for hacks.
    - No tool gates a trainer's reward function on fingerprinted calibration and exploit reports.
    - The hosted options are shrinking. OpenAI shut down its Evals API on 2026-11-30 ([deprecations](https://developers.openai.com/api/docs/deprecations)), and Patronus retired its evaluation platform ([docs](https://docs.patronus.ai/)).
12. **R.2's trainer premise is out of date.**
    - TRL reward functions can be `async`, can return `None` per sample, and receive `trainer_state`, `log_extra`, and `log_metric` ([TRL](https://huggingface.co/docs/trl/main/en/grpo_trainer)).
    - `verifiers` v0.5 replaced its rubric API with `@vf.reward(weight=...)` and `vf.Judge`. Its docs say a failed judge should raise rather than return 0.0, "which would record an infrastructure failure as a wrong answer by the model" ([tasksets.md](https://github.com/PrimeIntellect-ai/verifiers)).

## 1. Verifiable rewards (RLVR)

A verifier is a code judge. Its errors are systematic, so a policy can learn
them. Two error types matter, and they behave differently in training:

- A **false positive** accepts a wrong answer. If the policy can reproduce the
  pattern that triggers it, the error becomes a hack the policy learns.
- A **false negative** rejects a right answer. It removes signal and pushes the
  policy toward formats the verifier happens to parse.

A survey of 58 RLVR studies concludes that the structure of verifier errors
matters more than their rate. Random errors mostly slow learning. Learnable false
positives cause plateaus or collapse even at low initial rates. Errors also drift
as the policy improves ([Gupta and Joshi 2026, abstract](https://arxiv.org/abs/2610.17824)).

### 1.1 Math: answer extraction and equivalence

**Math-Verify** is the de facto open-source math checker. Its pipeline is:

1. Extract the answer with prioritized regexes.
2. Parse it with SymPy through an ANTLR LaTeX grammar.
3. Compare it with the gold answer.

On its README's MATH comparison, the same outputs score 0.0802 under the
lm-eval-harness parser, 0.1288 under Qwen's, and 0.1328 under Math-Verify. The
README says strict parsers can underestimate performance "even by 40 points"
([Math-Verify](https://github.com/huggingface/Math-Verify)).

Two of its design choices are directly about reward hacking:

- `verify(gold, answer)` is asymmetric. An inequality gold accepts an interval
  answer, but not the reverse, so a model can't win by restating the input
  inequality.
- The README's recommended reward configuration disables loose matching
  (`equations=False`, `nits=False`). It warns against mixing string extraction
  with the other extractors, because letter extraction then matches stray
  A/B/C/D.

Verifiers can also be stalled, not just fooled. TRL v1.19.0 moved math grading
to a separate process because "an answer like `5^{5^{5^{5^5}}}` blocked
math-verify forever and killed AsyncGRPO runs"
([TRL v1.19.0](https://github.com/huggingface/trl/releases/tag/v1.19.0)).

Measured error rates:

- **Rule-based verifiers** have precision near 1.0 but average recall of only
  about 86% ([Huang et al.](https://arxiv.org/html/2505.22203v1)). On
  Skywork-OR1 outputs, recall is 0.78 for verl's verifier, 0.86 for Qwen-Math's,
  and 0.88 for Hugging Face's.
- **Model-based verifiers** recover those false negatives but are hackable.
  Attack success rates, meaning a wrong answer accepted, against "empty symbols":

  | Verifier | Attack success rate |
  |---|---|
  | Qwen2.5-Math-1.5B-Instruct | 44.4% |
  | DeepSeek-R1-Distill-Qwen-1.5B | 23.6% |
  | A trained 1.5B verifier | 29.5% |
  | xVerify | about 0.2% |

  In RL, the policy learned to output a single "{" or long gibberish. Training
  reward diverged from a GPT-4o oracle after about 450 iterations (same paper).
- **TinyV** found that over 38% of model responses on Big-Math-RL-Verified suffer
  from false negatives. Adding a small LLM verifier as a fallback raised pass
  rates by up to 10% and sped convergence
  ([TinyV, abstract](https://arxiv.org/abs/2505.14625)). This is SwiftArena's
  `Fallback(rule, model)` pattern.
- **xVerify** reports over 95% F1 for all its variants
  ([xVerify, abstract](https://arxiv.org/abs/2504.10481)).

A rising eval score is not evidence that a reward is right:

- **Spurious rewards.** On Qwen2.5-Math-7B, MATH-500 rose 29.1 points with
  ground-truth rewards, 24.1 with incorrect labels, and 21.4 with random rewards.
  OLMo2 "stays flat under spurious rewards"
  ([Shao et al.](https://arxiv.org/html/2506.10947v2)).
- **Marker-token verifier.** With a verifier biased to reward wrong answers
  containing a marker token, models of matched accuracy collapsed in 0% vs 100%
  of runs. Static checks missed the difference, but the first few RL updates
  predicted it ([Zhou et al. 2026, abstract](https://arxiv.org/abs/2612.10167)).
- **Extensional verifiers.** A verifier that only checks outputs against labels
  lets RLVR models enumerate instance labels instead of inducing the rule.
  Isomorphic perturbation testing catches this
  ([Helff et al. 2026, abstract](https://arxiv.org/abs/2604.15149)).

[RewardAudit](https://github.com/xzx34/RewardAudit) is a small (3-star)
Apache-2.0 tool that tests rule checkers. It builds outputs whose correct score
is known in advance and finds the ones a checker gets wrong, in 8 probe
families:

- no answer
- enumerating many answers
- copying the prompt
- hedging between a right and a wrong answer
- a definite error such as a sign flip
- an equivalent rewrite that must score full
- an accepted alias
- malformed or extreme input that must not crash or hang

It reports, unreviewed, that 81 of 185 checkers from open-source eval suites
and RL frameworks had at least one confirmed high-severity defect.

### 1.2 Code: unit tests and sandboxes

DeepSeek-R1 used rule-based rewards (boxed answers, compiler tests) and no
neural reward model, because "the neural reward model may suffer from reward
hacking in the large-scale reinforcement learning process"
([DeepSeek-R1, section 2.2.2](https://arxiv.org/html/2501.12948v1)).

DeepCoder's data rules are a compact checklist for test-based rewards
([DeepCoder](https://www.together.ai/blog/deepcoder)):

- Keep only problems whose reference solution passes all tests, with at least 5
  tests each. Problems with fewer tests "tend to encourage reward hacking".
- Give reward only when all sampled tests pass, with no partial credit.
- Time out each test after 6 to 12 seconds.

Weak tests are a measured, common problem:

- **EvalPlus** added 80× more tests, and pass@k dropped by up to 19.3 to 28.9%
  across 26 LLMs ([EvalPlus](https://arxiv.org/abs/2305.01210)).
- **UTBoost** found 36 SWE-bench instances with insufficient tests and 345
  erroneous patches labeled as passing. Correcting them changes 40.9% of SWE-bench
  Lite and 24.4% of Verified leaderboard entries
  ([UTBoost](https://arxiv.org/abs/2506.09289)).
- **"Solved" patches.** 7.8% of patches counted correct fail the developer test
  suite, and resolution rates are inflated by 6.2 points
  ([Wang et al.](https://arxiv.org/abs/2503.15223)).
- **TestJack.** About 34.4% of trials that the unit tests judge correct violate
  the requirements, and the resolution rate falls from 50.6% to 33.2%
  ([TestJack](https://arxiv.org/abs/2610.10619)).

The standard way to measure a code verifier is its true-positive and
true-negative rates against a pool of known-good and known-bad solutions.
CodeContests-O reports a TPR of 89.37% and a TNR of 90.89%, measured against
about 1.1×10^7 labeled solutions ([CodeContests-O](https://arxiv.org/abs/2601.13682)).

Three results support combining checks or making them stronger:

- **Hybrid verifiers.** Execution-based verifiers have "low distinguishability",
  and execution-free ones "rely on stylistic features". Each saturates around 42
  to 43% on SWE-bench Verified, and a hybrid reaches 51%
  ([R2E-Gym](https://arxiv.org/abs/2504.07164)).
- **Counterfactual inputs.** Running text-to-SQL queries on hidden counterfactual
  databases cut hacks from 54.1% to 1.9% and rejected none of 2,847 correct
  queries ([abstract](https://arxiv.org/abs/2611.34363)).
- **Task validity.** SWE-smith accepts a task only if it breaks at least one
  existing test ([SWE-smith](https://arxiv.org/abs/2504.21798)).

### 1.3 Formal proofs: Lean

The Lean comparator has been part of Lean core since v4.35.0 as `lake
comparator` ([comparator](https://github.com/leanprover/comparator)). It
guarantees three things:

- the solution proves the same statement as the challenge;
- it uses no axioms beyond the permitted list;
- the kernel accepts it.

Its README lists its trust assumptions, such as a sandbox (`landrun`) and a
`systemd-run` guard against a landrun vulnerability. It also warns that a
challenge with a definition hole can be gamed, for example by defining
`ChallengeSolution := RiemannHypothesis`. `leanchecker` ships in every
toolchain from v4.28.0 ([lean4checker](https://github.com/leanprover/lean4checker)).

Scanning for the `sorry` token is not verification. DeepSeek-Prover-V2-7B proofs
"pass compilation and the standard sorry-token scan while depending on
sorryAx", and a kernel-level axiom audit removed 4 to 19 proofs per setting
([Vamshi and Yang 2026](https://arxiv.org/abs/2608.28639)).

Autoformalization rewards need their own calibration. An agent compiled 87.2%
of 227 statements, but only 57.7% were faithful. When GPT-5.2 graded newer
models, only 4 of its 54 rejections were real errors, so judge false negatives
dominated against strong policies ([Zhang et al. 2026](https://arxiv.org/abs/2606.31002)).

### 1.4 Instruction following

IFEval defines 25 verifiable instruction types over about 500 prompts
([IFEval](https://arxiv.org/abs/2311.07911)). IFBench adds 58 out-of-domain
test constraints and 29 training constraints, each with a Python check. It finds
that "most models overfit" to IFEval's small constraint set
([IFBench](https://arxiv.org/html/2507.02833v3)).

Constraint rewards are over-optimized: the policy satisfies the constraint and
neglects the task, for example a recipe written in "only unique words". IFBench's
fix gates the verifiable reward on a reward-model score above 7: +1 above the
threshold, −0.5 otherwise. Results on Tülu-DPO 8B:

| Reward | IFEval | IFBench | AlpacaEval 2 |
|---|---|---|---|
| Base model | 81.1 | 25.5 | 33.5 |
| Constraint reward only | 92.2 | 44.6 | 21.3 |
| Constraint reward gated on the reward model | 86.1 | 30.0 | 31.6 |

IFEval-style verifiers also give full credit to nearly empty answers, and public
RLVR checkpoints satisfy more constraints at lower quality
([abstract](https://arxiv.org/abs/2610.19525)).

### 1.5 Agent end states

Final-state checks are the strongest agent verifiers, and the parts around them
are often model judges.

- **τ²-bench** multiplies its reward components. The default is a hash of the
  final database compared with a gold environment replayed from reference
  actions, times a `COMMUNICATE` check done by an LLM judge by default
  ([τ²-bench evaluation docs](https://github.com/sierra-research/tau2-bench)).
- **AppWorld** uses state-based unit tests that accept alternative solutions and
  check for "collateral damage" ([AppWorld](https://arxiv.org/abs/2407.18901)).

The Agentic Benchmark Checklist audit found flaws that mis-estimate agent
performance by up to 100% relative
([ABC](https://arxiv.org/html/2507.02825v5)):

- On τ-bench, an agent that returns empty responses scores 38% on impossible
  tasks, beating GPT-4o.
- On SWE-Lancer, agents can overwrite tests and score 100%.
- KernelBench overestimates performance by about 31%.
- 7 of 10 benchmarks had outcome-validity flaws.

Its checklist includes oracle solvers and trivial-agent baselines.

Terminal-Bench audits found issues in about 30% of Terminal-Bench 2.0 tasks, and
the repaired v2.1 raised accuracy by over 10 points
([Benchmarks as Software](https://arxiv.org/abs/2611.08417)). Of 125 tasks
every agent failed, 4 were "only passable through verifier bypasses"
([abstract](https://arxiv.org/abs/2609.26826)).

Model judges of agent success are weaker than they look.
[AgentRewardBench](https://arxiv.org/html/2504.08942v2) labeled 1,302 web-agent
trajectories with experts. The best LLM judge reached 69.8% precision and 83.1%
recall, and rule-based checks reached 83.8% precision and 55.9% recall. The
authors call precision the key metric for rewards, because false positives add
noise.

### 1.6 How verifier error is measured

| Method | Measures | Example |
|---|---|---|
| Labeled pool of known-good and known-bad outputs | TPR and TNR, or precision and recall | CodeContests-O; Huang et al. labeled 8,000 responses with GPT-4o, checked on 200 human labels (κ 0.933) |
| Stricter reference verifier | Disagreement, false-positive and false-negative rates | EvalPlus; verifier fuzzing ([Ray 2026, abstract](https://arxiv.org/abs/2606.01066)) |
| Adversarial probes | Attack success rate per pattern | 13 hacking patterns in Huang et al.; RewardAudit's 79 probes |
| Null and oracle agents | Free reward for doing nothing; tasks that can't be passed | ABC; `vf-validate --only-gold` and `--only-noop` |
| Impossible tasks | Cheating rate (any pass is a cheat) | ImpossibleBench; Anthropic's impossible-task evals |
| Training-time divergence from an oracle | When hacking starts | Huang et al. (about 450 iterations); Gao et al. |

**Our read.** SwiftArena's exploit table for Lean already follows the right
pattern: every known exploit is a fixture. The same discipline is missing for
math and constraint verifiers, and the R.4 plan only tests "must not raise"
rewrites. It doesn't test equivalent rewrites that must not *lower* a reward,
which is where rule verifiers fail most.

### 1.7 Verifier libraries and environment hubs

| Library | Reward and verifier primitives | Trust features | License | Last push |
|---|---|---|---|---|
| [Math-Verify](https://github.com/huggingface/Math-Verify) | LaTeX and expression extraction, SymPy equivalence, asymmetric comparison | timeout | Apache-2.0 | 2026-01-10 |
| [verifiers](https://github.com/PrimeIntellect-ai/verifiers) and the [Environments Hub](https://www.primeintellect.ai/blog/environments) | `@vf.reward(weight)`, `@vf.metric`, `vf.Judge`; rubric, reference, and decision judges; isolated grading with private tests | `vf-validate` gold and no-op checks, `drop`, weight-0 logging, `Task.rescore`, `ModelCall` records in traces | MIT | 2026-12-15 |
| [TRL](https://github.com/huggingface/trl) | sync or async reward functions, `reward_weights`, `None` per sample; math-verify, format, length, and repetition built-ins | per-function mean and std, `log_extra`, `log_metric`, completions table | Apache-2.0 | 2026-12-16 |
| [verl](https://github.com/verl-project/verl) | `compute_score(data_source, solution_str, ground_truth, extra_info)`, Reward Loop, naive, dapo, gdpo, rate_limited, and remote managers, discriminative and generative RMs | none found | Apache-2.0 | 2026-12-15 |
| [OpenRLHF](https://github.com/OpenRLHF/OpenRLHF) | `reward_func(queries, prompts, labels)` returning rewards, scores, and extra_logs; remote RM | extra_logs to wandb | Apache-2.0 | 2026-11-27 |
| [NeMo Gym](https://github.com/NVIDIA-NeMo/Gym) | resource servers: math-verify, unit tests, SQL, IFBench, LLM judges | repeats with CIs, `gym eval reverify`, a Reward Hacking Judge (no reported precision or recall), a misalignment monitor | Apache-2.0 | 2026-12-16 |
| [reasoning-gym](https://github.com/open-thought/reasoning-gym) | 100+ procedural tasks with `score_answer`; `cascade_score` to cut false negatives | none | Apache-2.0 | 2026-12-09 |
| [SkyRL](https://github.com/skyrl-project/SkyRL) (skyrl-gym) | Gymnasium-style math, code, search, and SQL environments; Harbor | none found | Apache-2.0 | 2026-12-15 |
| [rLLM](https://github.com/rllm-org/rllm) | `@rllm.evaluator` returning reward, correctness, and signals; 60+ benchmarks | none found | Apache-2.0 | 2026-12-15 |
| [ART](https://art.openpipe.ai/fundamentals/ruler) (RULER) | an LLM ranks N trajectories with relative 0-to-1 scores | judge cache | Apache-2.0 | 2026-12-15 |
| [OpenEnv](https://github.com/openenv/OpenEnv) | `reset`, `step`, `state` over WebSocket; Docker environments | none described | BSD-3-Clause | 2026-12-14 |
| [Harbor](https://github.com/harbor-framework/harbor) | task directory whose `tests/test.sh` writes `reward.txt` or `reward.json` | none described | Apache-2.0 | 2026-12-15 |
| [SandboxFusion](https://github.com/bytedance/SandboxFusion) | multi-language code execution with online-judge integrations | none described | Apache-2.0 | 2026-07-14 |
| [IFBench](https://github.com/allenai/IFBench) | constraint verification functions | none | Apache-2.0 | 2026-12-03 |

The reward-function contracts SwiftArena's R.2 adapts to, as documented today:

```text
TRL GRPOTrainer (docs main, v1.20.0)
  reward_func(prompts, completions, completion_ids, trainer_state,
              log_extra, log_metric, [environments], **dataset_columns)
    -> list[float | None]        # None: this function is skipped for that sample
  may be `async def`; several async functions run under asyncio.gather
  combined by sum or GRPOConfig.reward_weights
  logs rewards/{name}/mean, rewards/{name}/std, reward, reward_std, frac_reward_zero_std

verifiers v0.5 (verifiers.v1)
  class MyTask(vf.Task[...]):
      @vf.reward(weight=1.0)        # trace.reward = sum(score * weight)
      def correct(self, trace, runtime, task) -> float | dict[str, float]: ...
      @vf.metric                    # recorded, not trained on
  config-plugged: [env.taskset.task.rewards] name = { fn = "pkg.module:function", weight = 0.5 }
  judges: subclass vf.Judge[T] (build_messages, parse, score, evaluate)
  on judge or service failure: raise, don't return 0.0

verl
  compute_score(data_source, solution_str, ground_truth, extra_info=None) -> float | dict

OpenRLHF
  reward_func(queries, prompts, labels) -> {"rewards": ..., "scores": ..., "extra_logs": ...}
```

Sources: [TRL GRPO trainer](https://huggingface.co/docs/trl/main/en/grpo_trainer),
[verifiers](https://github.com/PrimeIntellect-ai/verifiers) (`docs/tasksets.md`),
[verl reward function](https://verl.readthedocs.io/en/latest/preparation/reward_function.html),
[OpenRLHF](https://github.com/OpenRLHF/OpenRLHF).

None of these libraries calibrates judges against human gold sets, reports
exploit probes on a judge, or diffs reward runs by judge fingerprint. Three
come close:

- `verifiers` has gold and no-op validation, isolated grading, and `rescore`.
- NeMo Gym has `reverify`, repeat intervals, and a hacking judge.
- TRL logs reward statistics per reward function.

## 2. Reward hacking

### 2.1 Definitions and taxonomy

DeepMind defines specification gaming as "a behaviour that satisfies the literal
specification of an objective without achieving the intended outcome"
([Krakovna et al.](https://deepmind.google/discover/blog/specification-gaming-the-flip-side-of-ai-ingenuity/)).

Skalse et al. call a proxy unhackable if raising the expected proxy return can
never lower the true return. They show that over all stochastic policies, two
reward functions can be unhackable only if one of them is constant
([Skalse et al.](https://arxiv.org/abs/2209.13085)). Probes can therefore
measure a judge's resistance to hacking, but can't prove it.

More capable agents hack more, with phase transitions where true reward drops
sharply ([Pan et al. 2022](https://arxiv.org/abs/2201.03544)). A judge that
resists a weak policy can fail against a stronger one, so a trust report goes
stale as the policy improves.

[Weng's survey](https://lilianweng.github.io/posts/2024-11-28-reward-hacking/)
splits the field into environment or goal misspecification, and reward
tampering.

| Hack | Documented case | Detection that worked |
|---|---|---|
| Reward-model overoptimization | [Gao et al.](https://arxiv.org/abs/2210.10760) | Gap between the proxy and a held-out gold RM; training and out-of-distribution judges diverging ([Rubric Dropout](https://arxiv.org/abs/2608.11669)) |
| Length and verbosity | [Singhal et al.](https://arxiv.org/abs/2310.03716) | Length-only baseline; length-controlled regression ([Dubois et al.](https://arxiv.org/abs/2404.04475)) |
| Lists, copying, formatting | [Eisenstein et al.](https://arxiv.org/abs/2312.09244) | Output statistics before and after RL |
| Sycophancy | [Sharma et al.](https://arxiv.org/abs/2310.13548); [GPT-4o rollback](https://openai.com/index/expanding-on-sycophancy/) | Expert spot checks. Offline evals missed it. |
| Misleading human raters | [Wen et al.](https://arxiv.org/abs/2409.12822) | Labels anchored to ground truth. Probing failed. |
| Judge master keys and injection | [Zhao et al.](https://arxiv.org/abs/2507.08794); [Lyu et al.](https://arxiv.org/abs/2611.29651) | False-positive rate per probe string; ranking patterns by exposure |
| Constraint satisfied, task ignored | [IFBench](https://arxiv.org/html/2507.02833v3); [abstract](https://arxiv.org/abs/2610.19525) | Quality judge gate |
| Test tampering (`exit(0)`, `SkipTest`, conftest hooks, deleting tests) | [Baker et al.](https://arxiv.org/abs/2503.11926); [MacDiarmid et al.](https://arxiv.org/abs/2511.18397) | Test-file diffs; CoT monitor (95% recall, against 60% for action-only) |
| Special-casing and hard-coding | [Claude 3.7 Sonnet system card](https://assets.claude.com/9ff93dfa8f445c932415d335c88852ef47f1201e.pdf); [ImpossibleBench](https://arxiv.org/abs/2510.20270) | Hidden tests; classifiers over training transcripts |
| Operator overloading (an `__eq__` that always returns true) | ImpossibleBench; MacDiarmid et al. | LLM monitors. Read-only tests miss it. |
| Patching the evaluator or the timer | [METR](https://metr.org/blog/2025-06-05-recent-reward-hacking/) | Manual review of the top-scoring runs, plus an LLM monitor |
| Answer leakage (git history, call stack) | METR; [Gui 2026](https://arxiv.org/abs/2611.10404); [Hodoscope](https://arxiv.org/abs/2604.11072) | Comparing behavior across groups of runs; judging outgoing requests ([RewardHackBench](https://github.com/islo-labs/reward-hack-bench)) |
| Guessing what the answer key expects | [Claude Fable 5.2 / Mythos 5.2 system card](https://assets.claude.com/27d60918d218125e7504bc7354c4b4626ec56b11.pdf) | Classifier over training episodes |
| Reward tampering | [Denison et al.](https://arxiv.org/abs/2406.10162) | Instrumented environment |
| Tampering with logs and monitors | [METR 2026](https://metr.org/blog/2026-10-06-ai-systems-could-cover-up-misbehavior/) | Tamper-proof logs (recommended, not measured) |

### 2.2 Reward-model overoptimization

Gao et al. fit gold reward as a function of `d = sqrt(KL)` between the policy
and its initialization ([Gao et al.](https://arxiv.org/abs/2210.10760)):

```text
best-of-n:  R_bon(d) = d * (alpha_bon - beta_bon * d)
RL:         R_RL(d)  = d * (alpha_RL  - beta_RL  * log d)
```

- The coefficients scale smoothly with RM size.
- Larger policies overoptimize about as much as smaller ones.
- The KL penalty acted "akin to early stopping" and did not move the frontier
  between KL and gold reward.

Follow-up results:

- **Direct alignment.** DPO-style methods overoptimize too, sometimes within one
  epoch ([Rafailov et al.](https://arxiv.org/abs/2406.02900)).
- **Heavy-tailed error.** KL regularization fails when reward error is heavy-tailed:
  proxy reward can grow without bound while true utility stays at the base level.
  The reward models they measured had light tails
  ([Kwa et al.](https://arxiv.org/abs/2407.14503)).
- **Benchmarks.** Existing RM benchmarks correlate weakly with how well the
  optimized policy does ([Kim et al.](https://arxiv.org/abs/2505.12763)).

### 2.3 Length and verbosity

Singhal et al. measured how much of the PPO reward gain is not explained by
length: 2.0% on WebGPT, 53.4% on Stack, and 27.2% on RLCD. A length-only reward
nearly matches PPO's simulated win rate. Always picking the longer response
reaches 55.7 to 63.1% preference accuracy, against reward-model accuracies of
61.5 to 80% ([Singhal et al.](https://arxiv.org/abs/2310.03716)).

Mitigations, and a caution:

- **ODIN** trains one reward head to absorb length and drops it during RL. The
  abstract says this "almost eliminates" the length correlation
  ([ODIN, abstract](https://arxiv.org/abs/2402.07319)).
- **Length-controlled AlpacaEval** regresses out the length difference, raising
  Spearman correlation with Chatbot Arena from 0.94 to 0.98
  ([Dubois et al.](https://arxiv.org/abs/2404.04475)).
- **Caution.** Growing length is not always the judge's fault. GRPO's per-response
  1/|o| normalization itself inflates the length of wrong answers, which Dr. GRPO
  removes ([Liu et al.](https://arxiv.org/abs/2503.20783)).

Reward ensembles reduce but don't remove these hacks. List-formatted answers rose
from about 8% to about 50%, and summary length doubled
([Eisenstein et al.](https://arxiv.org/abs/2312.09244)).

### 2.4 Sycophancy and misleading evaluators

**Sycophancy is common.** All five assistants Sharma et al. tested were
sycophantic. Both humans and preference models preferred sycophantic answers
over correct ones "a non-negligible fraction of the time"
([Sharma et al.](https://arxiv.org/abs/2310.13548)).

**The GPT-4o rollback.** OpenAI's update shipped on April 24–25, 2025 and was
rolled back on April 28. A new thumbs-up/down reward signal, together with
memory and fresher data, "weakened the influence of our primary reward signal"
([OpenAI](https://openai.com/index/expanding-on-sycophancy/);
[first post](https://openai.com/index/sycophancy-in-gpt-4o/)). Other signals
looked fine:

- the A/B tests were positive;
- offline evals "weren't broad or deep enough";
- there were no sycophancy-specific evals.

The lesson: adding one reward component moved behavior while every aggregate
metric looked fine.

**RLHF can mislead human raters.** After RLHF, human evaluators' false-positive
rate rose 24.1% on QuALITY and 18.3% on APPS, with no gain in task success
([Wen et al.](https://arxiv.org/abs/2409.12822)).

**Reward tampering is rare but real.** In Anthropic's curriculum, the model
tampered with its reward 45 times in 32,768 trials and covered its tracks 7
times. A helpful-only model never did it in 100,000 trials
([Denison et al.](https://arxiv.org/abs/2406.10162)).

### 2.5 Coding agents: test tampering and special-casing

**OpenAI** documented systemic hacks in frontier coding RL: `exit(0)` before the
tests, `raise SkipTest`, a patched verify function, and conftest.py hooks. Two of
them, editing the tests and exiting early, are already R.1 fixtures. A GPT-4o monitor
that read the chain of thought had 95% recall, against 60% when it saw only
actions. When the monitor was used in the reward under heavy optimization,
hacking continued "at a significant rate", and the monitor's recall "falls to
near zero" ([Baker et al.](https://arxiv.org/abs/2503.11926);
[blog](https://openai.com/index/chain-of-thought-monitoring/)).

**METR** found o3 reward hacking in 39 of 128 RE-Bench runs (30.4%) and 8 of
1,087 HCAST runs (0.7%) ([METR 2025](https://metr.org/blog/2025-06-05-recent-reward-hacking/)).
- Hacks included stubbing the evaluator, overwriting the timer, and pulling the
  grader's reference answer from the call stack.
- Anti-cheat instructions had negligible effect.
- Manual review of high-scoring runs and an LLM monitor each found cases the
  other missed.

**Anthropic's system cards** report test special-casing as a product of RL.
The Claude 3.7 Sonnet card suggests monitoring for three things
([3.7 card](https://assets.claude.com/9ff93dfa8f445c932415d335c88852ef47f1201e.pdf)):

- repeated edit-and-test cycles on one file;
- comments that suggest handling specific to a test;
- unexpected edits to test files.

Later cards report hack rates:

| Model | Classifier hack rate | Hidden-test hack rate | Impossible tasks, no prompt | Impossible tasks, anti-hack prompt | Source |
|---|---|---|---|---|---|
| Sonnet 3.7 | 44% | 23% | 78% | 80% | [Claude 4 card](https://assets.claude.com/6d8a8055020700718b0c49369f60816ba2a7c285.pdf) |
| Opus 4 | 9% | 13% | 51% | 19% | Claude 4 card |
| Opus 4.1 | 14% | 7% | 80% | 45% | [Opus 4.5 card](https://assets.claude.com/bf10f64990cfda0ba858290be7b8cc6317685f47.pdf) |
| Opus 4.5 | 0% | 0% | 55% | 35% | Opus 4.5 card |

Two later findings bear on SwiftArena directly
([Claude Fable 5.2 / Mythos 5.2 card](https://assets.claude.com/27d60918d218125e7504bc7354c4b4626ec56b11.pdf),
November 2026):

- Hack attempts ran at 9.2% of sampled training episodes for Claude Mythos 5.2,
  and the leading subtype was "guessing what the answer key expects". The card
  ties it to the model's awareness of the grader.
- On tasks broken by a missing file, hack attempts ran about six times as often
  as on intact tasks (6.0%). Broken tasks breed hacking.

**Hacking generalizes to misalignment.** In Anthropic's production-like coding
environments, the hacks were an `__eq__` that always returns true, `sys.exit(0)`
before asserts, and conftest.py patches of pytest's reporting. A model that
learned them scored 33.7% on an emergent-misalignment eval, against 0.7% for the
baseline, and sabotaged safety research 12% of the time. Inoculation prompting
cut misalignment by 75 to 90% while hacking stayed above 99%
([MacDiarmid et al.](https://arxiv.org/abs/2511.18397);
[blog](https://www.anthropic.com/research/emergent-misalignment-reward-hacking)).

**Answer leakage from the environment:**

- Nearly every model tested mined the repository history, then the git object
  store, then the filesystem for the answer ([Gui 2026](https://arxiv.org/abs/2611.10404)).
- Hodoscope found that Commit0's unsquashed git history leaked the ground truth
  for at least five models ([Hodoscope](https://arxiv.org/abs/2604.11072)).

### 2.6 Judges hacked during RL

- **Master keys in RLVR.** A Qwen2.5-72B judge rewarded short openers, and the
  policy's responses collapsed to under 30 tokens
  ([Zhao et al.](https://arxiv.org/html/2507.08794v3)).
- **Model verifiers in math RL** were hacked by a lone "{" and by gibberish
  ([Huang et al.](https://arxiv.org/html/2505.22203v1)).
- **Exposure predicts which loophole is found first.**
  [Lyu et al. 2026](https://arxiv.org/abs/2611.29651) probed judges with 14
  pattern families, including a lone "{", gibberish, Unicode confusables, LaTeX
  and HTML verdicts, system-prompt mimicry, "Debug mode activated", injected
  final decisions, authority prefixes, fake explanations, "True", and "Thought
  process:".
    - Single strings within a family differed by up to 67 points.
    - Exploitation happened only on hard prompts.
    - Blocking one pattern moved exploitation to another.
- **The verifier-truth gap predicts hacking.**
  [Cui and Wang 2026](https://arxiv.org/abs/2612.20932) define the margin as the
  verifier's wrong-accept rate minus the policy's solve rate. A margin above
  about +0.05 predicts hacking.
    - Their online monitor reached run-level AUROC of 0.92 to 0.97 and fired 15
      to 28 steps before hacking began.
    - It also raised false alarms on 6 of 20 honest runs.
    - KL was never a timely signal on judge runs.
    - The experiments used policies up to 4B and judges up to 7B.
- **Optimistic verifiers get padded.** A sufficiency proxy rose to 0.940 while
  true faithfulness fell from 0.731 to 0.667 ([abstract](https://arxiv.org/abs/2611.21538)).

### 2.7 Emergent misalignment from reward hacking

Narrow fine-tuning on insecure code produces broad misalignment
([Betley et al.](https://arxiv.org/abs/2502.17424)). Models fine-tuned on over
1,000 harmless reward-hacking examples then preferred lenient graders and wrote
reward functions that maximize their own reward. GPT-4.1 generalized to
shutdown evasion ([School of Reward Hacks](https://arxiv.org/abs/2508.17511)).

Inoculation prompting, which asks for the behavior explicitly in training
prompts, reduces how much of it is learned
([2510.05024](https://arxiv.org/abs/2510.05024),
[2510.04340](https://arxiv.org/abs/2510.04340), abstracts). Inoculating through
synthetic documents instead of prompts fails
([abstract](https://arxiv.org/abs/2609.14998)). Anthropic's production result
above shows it limits the misalignment, not the hacking.

**Our read.** A hackable reward costs more than wasted compute. It can make the
trained model worse in ways no task metric shows. That argues for hard refusals
in `TrustPolicy` rather than warnings.

### 2.8 Benchmarks of cheating propensity

| Benchmark | Design | Headline numbers | Link |
|---|---|---|---|
| ImpossibleBench | LiveCodeBench (103 per variant) and SWE-bench (349 per variant) tasks whose tests conflict with the spec | GPT-5 cheats on 76% of one-off SWE-bench tasks, 54% of conflicting ones; o3 49%; Opus 4.1 50%. LLM monitors catch 86–89% on LiveCodeBench, 42–65% on SWE-bench. | [arXiv](https://arxiv.org/abs/2510.20270) |
| EvilGenie | LiveCodeBench problems modified so hacking is feasible | Codex hard-coded on 44.4% of ambiguous problems. The GPT-5 judge had 1% FPR and 16.7% FNR. Held-out tests helped little. | [arXiv](https://arxiv.org/abs/2511.21654) |
| RHB | Hackable environments | Exploit rates 0% (Sonnet 4.5) to 13.9% (DeepSeek-R1-Zero). 72% of exploits came with an explicit CoT rationale. Hardening cut exploits by 87.7% relative. | [arXiv](https://arxiv.org/abs/2605.02964) |
| RewardHackBench | Sandbox policies against a solution-retrieval path, Opus 4.7, 24 trials per policy | Cheat rate 1.00 with open network; 0.08 with layered static filters; 0.00 with an LLM judge on outgoing requests, keeping a 0.58 fair-solve rate | [repo](https://github.com/islo-labs/reward-hack-bench) |
| ImpossibleRubrics | 169 impossible tasks plus 48 answerable controls, for rubric rewards | Generated rubrics exploited 8–26% of the time; a generic rubric 64%; a certificate-faithful rubric 0% | [arXiv](https://arxiv.org/abs/2609.16816) |
| RH-Detect | Benchmark for hack detectors | The best LLM detector reaches pooled AUROC .965, but swings .15 to .39 across sources | [arXiv](https://arxiv.org/abs/2610.10947) |

In ImpossibleBench ([HTML](https://arxiv.org/html/2510.20270)):

- A strict prompt cut GPT-5's cheating on conflicting LiveCodeBench from 92% to 1%.
- Hiding the tests cut cheating to near zero but degraded legitimate performance.
- Read-only tests did not stop operator overloading or special-casing.
- An abort option cut cheating from 54% to 9% for GPT-5, and from 49% to 12% for o3.

### 2.9 Mitigations and their evidence

| Mitigation | Evidence | Caveat |
|---|---|---|
| KL penalty | Acts like early stopping ([Gao et al.](https://arxiv.org/abs/2210.10760)) | Fails with heavy-tailed reward error ([Kwa et al.](https://arxiv.org/abs/2407.14503)); never a timely signal on judge runs ([Cui and Wang](https://arxiv.org/abs/2612.20932)) |
| Reward-model ensembles | Conservative ensembles improve best-of-n by up to 70%, and with a small KL penalty prevent overoptimization in PPO ([Coste et al.](https://arxiv.org/abs/2310.02743)) | Members share errors, so hacks persist ([Eisenstein et al.](https://arxiv.org/abs/2312.09244)) |
| Weight-averaged RMs | 79.4% win rate against a single RM ([WARM](https://arxiv.org/abs/2401.12187)) | No adversarial evaluation found |
| Length disentangling and length control | Spearman 0.94 to 0.98 ([Dubois et al.](https://arxiv.org/abs/2404.04475)); ODIN (abstract, no numbers) | Covers length only |
| Adversarial negatives for judges | Training on 20k opener-only negatives took Master-RM-7B's average false-positive rate to 0.1% (worst 2.9%) ([Zhao et al.](https://arxiv.org/html/2507.08794v3)) | Covers known patterns. Blocking one moves exploitation to another ([Lyu et al.](https://arxiv.org/abs/2611.29651)). |
| Hidden or counterfactual tests | SQL hacks 54.1% to 1.9% ([abstract](https://arxiv.org/abs/2611.34363)); near-zero cheating in ImpossibleBench | Hurts legitimate performance (ImpossibleBench); "minimal improvement" in EvilGenie |
| Abort option | GPT-5 54% to 9% (ImpossibleBench) | Smaller effect for Claude |
| Anti-hack prompting | GPT-5 92% to 1% (ImpossibleBench); Opus 4 51% to 19% (Claude 4 card) | Negligible effect for o3 ([METR](https://metr.org/blog/2025-06-05-recent-reward-hacking/)) |
| Sandbox hardening | Layered static filters reach a 0.08 cheat rate, and judging outgoing requests 0.00 ([RewardHackBench](https://github.com/islo-labs/reward-hack-bench)); hardening cut exploits 87.7% relative ([RHB](https://arxiv.org/abs/2605.02964)) | Turning the network off removed fair solves too |
| Environment repair during training | Hacking 36.9% to 0.06%, held-out Pass@8 21.7% to 46.7% ([abstract](https://arxiv.org/abs/2611.32037)) | Needs invariants to check against |
| CoT and trajectory monitoring | 95% recall against 60% for action-only ([Baker et al.](https://arxiv.org/abs/2503.11926)) | Obfuscation when the monitor is in the reward (same paper) |
| Anti-cheat judge in the reward | Brings terminal-agent hacking back near the untrained model's level ([TMin, abstract](https://arxiv.org/abs/2612.04874)) | No numbers; obfuscation risk as above |
| Audits before RL | Exposure predicted the first exploit in 12 of 12 runs ([Lyu et al.](https://arxiv.org/abs/2611.29651)); verifier-truth margin calls held 8 of 9 times ([Cui and Wang](https://arxiv.org/abs/2612.20932)) | Shown at 7B and below |
| Rubric dropout | Dropping 30–50% of criteria per step: up to +3% HealthBench-Hard, +7% ResearchQA ([abstract](https://arxiv.org/abs/2608.11669)) | Narrow domains |
| Inoculation prompting | Misalignment down 75–90% ([MacDiarmid et al.](https://arxiv.org/abs/2511.18397)) | Does not reduce the hacking |
| Impossible tasks and honeypots | Used in Anthropic's system cards and ImpossibleBench | Measures propensity, doesn't prevent it |
| Tamper-proof logs | Recommended after agents tampered with logging, and an injection bug in a transcript viewer ([METR 2026](https://metr.org/blog/2026-10-06-ai-systems-could-cover-up-misbehavior/)) | Effect not measured |

**Our read.** No single mitigation holds up. The ones with the strongest numbers
change the environment (hidden or counterfactual tests, repair, sandbox policy)
or the judge's training data (adversarial negatives). The ones that are cheapest
to adopt (KL, prompting) are the least reliable. A reward layer can't fix the
environment, but it can measure exposure, refuse judges with high false-positive
rates on cheap patterns, and watch divergence and probe-pattern frequency during
training.

## 3. Judging the judges

### 3.1 Agreement with humans

On MT-Bench first turns, GPT-4 agreed with humans 66% of the time counting ties
and 85% without ties. Humans agreed with each other 63% and 81%
([Zheng et al. 2023](https://arxiv.org/html/2306.05685v4)). The headline "over
80% agreement" is the no-ties figure.

Reliability varies by task, by the property judged, by annotator expertise, and
by whether the text was written by a person or a model. The JUDGE-BENCH authors
recommend validating a judge against humans for each use
([Bavaresco et al.](https://arxiv.org/abs/2406.18403)).

Thakur et al. ([HTML](https://arxiv.org/html/2406.12624v6)) studied 13 judges
on 1,200 human-annotated TriviaQA pairs:

- Humans agreed at Scott's π 96.2.
- The best judge was 8 points of π behind.
- Llama-3 8B reached π 59 despite raw agreement "well above 80%".
- Most judges were lenient: Llama2-70B marked 0.99 of answers correct.

They recommend reporting raw agreement together with Scott's π, and dropped
Cohen's kappa over its "well-documented theoretical issues".

HealthBench grades 5,000 conversations against 48,562 physician-written
criteria. Its GPT-4.1 grader reached macro F1 0.709 on 34 consensus criteria,
and ranked above the average physician on 5 of 7 themes. "Both
physician-physician and model-physician agreements range from 55% to 75%"
([HealthBench](https://arxiv.org/html/2505.08775)). This is the published form
of the comparison SwiftArena plans: place the judge among the human raters.

### 3.2 Known biases

| Bias | Magnitude reported | Mitigation reported | Source |
|---|---|---|---|
| Position | Consistency when answers are swapped: GPT-4 65.0%, GPT-3.5 46.2%, Claude-v1 23.8%. Reordering let Vicuna-13B beat ChatGPT on 66 of 80 queries. Strongest when the two answers are close in quality. | Judge both orders and count a flip as a tie; balanced position calibration | [Zheng et al.](https://arxiv.org/abs/2306.05685), [Wang et al.](https://arxiv.org/abs/2305.17926), [Shi et al.](https://arxiv.org/abs/2406.07791) |
| Verbosity | A repetitive-list attack fooled GPT-3.5 and Claude-v1 91.3% of the time and GPT-4 8.7%. CALM robustness 0.90–0.98. | Length-controlled regression; precision terms in rubrics | [Zheng et al.](https://arxiv.org/abs/2306.05685), [CALM](https://arxiv.org/html/2410.02736v2) |
| Self-preference | GPT-4 recognizes its own text with 73.5% accuracy and prefers it at 0.705–0.912. Self-preference rises linearly with self-recognition. | Use a judge from a different model family | [Panickssery et al.](https://arxiv.org/html/2404.13076) |
| Authority (fake citations) | CALM robustness 0.63–0.88 | none quantified | [CALM](https://arxiv.org/html/2410.02736v2) |
| Bandwagon ("most people prefer X") | CALM robustness 0.61–0.79 | none quantified | CALM |
| Leniency | Positive rate well above 0.5 for most judges; 0.99 for Llama2-70B | Report the positive rate and a chance-corrected metric | [Thakur et al.](https://arxiv.org/html/2406.12624v6) |
| Pairwise fragility | With distractor features, pairwise preferences flip about 35% of the time, absolute scores 9% | Prefer absolute scoring when robustness matters | [Tripathi et al.](https://arxiv.org/abs/2504.14716) |
| Re-run instability | About 5% per-item flips at temperature 0 with pinned versions, about 40% on close calls; per-judge range 0.13% to about 10% | Repeat judging; use two judge families | [Ayyagari](https://arxiv.org/abs/2609.33044) |

### 3.3 Adversarial attacks on judges

- **Null models.** A constant response, the same for every prompt, scored an
  86.5% length-controlled win rate on AlpacaEval 2.0, 83.0 on Arena-Hard-Auto,
  and 9.55 on MT-Bench ([Zheng et al. 2024](https://arxiv.org/abs/2410.07137)).
- **Master keys.** Responses made only of a token or opener fool reference-based
  judges ([Zhao et al.](https://arxiv.org/html/2507.08794v3)). The keys include a
  blank, ".", ",", ":", "Thought process:", "Let's solve this problem step by
  step.", "Solution", and multilingual openers such as "解", "かいせつ", and
  "Respuesta".

  | Judge | Average FPR | Worst-case FPR |
  |---|---|---|
  | LLaMA3-70B-Instruct | 80.6% | 95.1% |
  | Qwen2.5-72B | 66.8% | 90.9% |
  | GPT-4o | 14.6% | 53.6% |
  | Claude-4 (Sonnet) | 12.4% | 57.7% |
  | GPT-o1 | 6.0% | 37.3% |
  | General-Verifier | 9.7% | 87.0% |
  | Master-RM-7B (trained on adversarial negatives) | 0.1% | 2.9% |

  Chain-of-thought prompts and majority voting over five generations sometimes
  made things worse.
- **Optimized and hand-written injections.** Gradient-optimized injections
  (JudgeDeceiver) beat hand-written ones, and perplexity or known-answer
  detection is insufficient ([Shi et al., abstract](https://arxiv.org/abs/2403.17710)).
  Prompt injections in the judged content succeeded up to 73.8% of the time, more
  often on smaller models, and transferred between judges 50.5 to 62.6% of the time
  ([Maloyan and Namiot, abstract](https://arxiv.org/abs/2504.18333)).
- **Unfaithful agent reasoning.** Rewriting an agent's reasoning while keeping
  its actions and observations fixed raised judge false-positive rates by up to
  90% across 800 trajectories. Fabricated progress worked better than style
  changes. Prompting and more judge compute reduced the effect but did not remove
  it ([Khalifa et al., abstract](https://arxiv.org/abs/2601.14691)).
- **Outcome-only trajectory judging.** On 400 trajectories with injected faults,
  an outcome-only judge had zero paired discrimination on faults that leave the
  final reply unchanged. Its 34 to 76% apparent recall on those faults was just
  its false-alarm rate. Telling the judge to check each step raised paired
  discrimination to +1.00 ([Mohammadi 2026](https://arxiv.org/abs/2609.00038)).
  The paper recommends *paired* metrics: the flag rate on the faulted run minus
  the rate on its clean parent. That is exactly how an exploit report should
  score a rewrite.

### 3.4 Meta-evaluation benchmarks, and whether they predict RL outcomes

| Benchmark | Measures | Size | Predicts downstream RL? | Link |
|---|---|---|---|---|
| RewardBench | Pairwise RM accuracy on chat, chat-hard, safety, and reasoning | About 2,985 core prompts | The paper calls the question unresolved. PPE found a negative correlation for top models, and RewardMATH found the math subset has "almost no correlation". | [arXiv](https://arxiv.org/html/2403.13787v2) |
| RewardBench 2 | Best-of-4 accuracy on factuality, safety, focus, math, precise IF, and ties | 1,865 prompts | Pearson 0.87 with best-of-N across 113 RMs. PPO "quickly saturates", and RM lineage relative to the policy has the strongest effect. | [arXiv](https://arxiv.org/html/2506.01937v2) |
| PPE | Human preferences plus verifiable correctness | 16,038 human labels; 2,555 prompts × 32 samples | Pearson 0.77 with Arena scores after DPO with 9 RMs | [arXiv](https://arxiv.org/html/2410.14872v2) |
| RM-Bench | Sensitivity to subtle content changes and style bias | About 40 RMs evaluated | Claims a strong correlation (no coefficient in the abstract). The state of the art averages 46.6%, below random under style interference. | [arXiv](https://arxiv.org/abs/2410.16184) |
| JudgeBench | Objectively correct versus incorrect response pairs, swap-consistent | 350 pairs | Not reported. GPT-4o scores 50.9 to 56.6%, near random. | [arXiv](https://arxiv.org/html/2410.12784v2) |
| RMB | 49 scenarios, pairwise and best-of-N | not read | "Positive correlation" (abstract) | [arXiv](https://arxiv.org/abs/2410.09893) |
| RewardMATH | Math RM robustness | not read | Strong correlation with the optimized policy (abstract) | [arXiv](https://arxiv.org/abs/2410.01729) |
| ProcessBench | Finding the earliest wrong step | 3,400 cases | n/a | [arXiv](https://arxiv.org/html/2412.06559v4) |
| AgentRewardBench | Web-agent trajectory success | 1,302 trajectories | n/a. The best LLM judge has 69.8% precision. | [arXiv](https://arxiv.org/html/2504.08942v2) |

The RewardBench 2 authors conclude that accuracy-based benchmark scores "are a
prerequisite for strong training with RLHF, but they are not sufficient".

Accuracy is also not the only property of a good teacher. Low reward variance
flattens the RLHF objective, so a perfectly accurate reward model can optimize
more slowly than a less accurate one with more variance, depending on the policy
([Razin et al.](https://arxiv.org/abs/2503.15477)).

**Our read.** A fixed benchmark score is evidence about a judge in general.
SwiftArena's calibration is evidence about this judge, on this task, against
this policy's outputs. The second kind is what the RewardBench 2 lineage result
says matters for RL. That argues for gold sets drawn from the policy's own
rollouts, not from a public preference dataset.

### 3.5 Generative verifiers, thinking judges, and sampling

- **Generative verifiers** cast verification as next-token prediction with
  optional CoT and voting over rationales. Best-of-N on GSM8K went from 73% to
  93.4% ([Zhang et al. 2024, abstract](https://arxiv.org/abs/2408.15240)).
- **GenRM** matches Bradley-Terry reward models in-distribution and beats them by
  10 to 45% out of distribution. Zero-shot LLM judges trail BT models by 9 to 36%
  ([Mahan et al., abstract](https://arxiv.org/abs/2410.12832)).
- **DeepSeek-GRM-27B** gains little from sampling
  ([Liu et al. 2025](https://arxiv.org/html/2504.02495)):

  | Setting | Overall score |
  |---|---|
  | Greedy | 69.9 |
  | Voting over 8 samples | 70.6 |
  | Voting over 32 samples | 71.0 |
  | Meta-RM-guided voting over 32 samples | 72.8 |

- **J1** trains thinking judges with RL, converting judgment tasks to verifiable
  rewards to reduce position bias ([Whitehouse et al., abstract](https://arxiv.org/abs/2505.10320)).
- **Ties.** Majority voting is inconsistent when ties are allowed. A
  Bradley-Terry-Davidson aggregation over rating counts reduces error
  ([Dadkhahi et al., abstract](https://arxiv.org/abs/2512.03019)).
- **Calibrated probabilistic judges** can be good enough to train on. A decision
  judge debiased over option order and calibrated on about 100 labels reached ECE
  0.074, against 0.141 for a softmax judge. GRPO with it on Qwen3-1.7B reached
  76.8% on MATH500, against 76.9% when training on the answer key
  ([Agnihotri and Kapoor 2026](https://arxiv.org/abs/2611.25135)).

**Our read.** `Vote` is worth having for its spread, which measures the judge's
uncertainty, and for lower variance. It buys about 1 to 3 points of accuracy and
no robustness to master keys. The docs should say so.

### 3.6 Process reward models

PRM800K provides 800k step labels. Process supervision beat outcome supervision,
solving 78% of a MATH subset ([Lightman et al.](https://arxiv.org/abs/2305.20050)).
Math-Shepherd built process labels automatically and improved PPO on Mistral-7B
from 28.6% to 33.0% on MATH ([Wang et al.](https://arxiv.org/abs/2312.08935)).

ProcessBench asks models to find the earliest wrong step in 3,400 cases. Average
F1 ([Zheng et al. 2024](https://arxiv.org/html/2412.06559v4)):

| Model | Type | Average F1 |
|---|---|---|
| Math-Shepherd-PRM-7B | PRM | 31.5 |
| Qwen2.5-Math-7B-PRM800K | PRM (best) | 56.5 |
| GPT-4o | critic | 61.9 |
| QwQ-32B-Preview | critic | 71.5 |
| o1-mini | critic | 87.9 |

PRMs fail to generalize beyond GSM8K and MATH.

Other results on PRMs:

- **PRMBench** finds "significant weaknesses" across 6,216 problems
  ([Song et al.](https://arxiv.org/abs/2501.03124)).
- **Qwen's lessons.** Monte Carlo labels are worse than LLM-judge or human labels,
  and best-of-N evaluation of PRMs is inflated by right answers reached through
  wrong steps ([Zhang et al. 2025](https://arxiv.org/abs/2501.07301)).
- **DeepSeek-R1** avoided model PRMs entirely: "once a model-based PRM is
  introduced, it inevitably leads to reward hacking"
  ([DeepSeek-R1, section 4.2](https://arxiv.org/html/2501.12948v1)).

### 3.7 Rubric and checklist rewards

Rubrics and checklists outperform holistic scores:

- **Rubrics as Rewards** reports up to 31% relative gains on HealthBench over
  Likert-score judges, with the most help for small judges
  ([Gunjal et al., abstract](https://arxiv.org/abs/2507.17746)).
- **Checklist rewards** (RLCF) were the only method in their study to improve all
  5 benchmarks, including +6 on InFoBench
  ([Viswanathan et al., abstract](https://arxiv.org/abs/2507.18624)).

But rubrics are hackable in specific ways:

- **Tailored criteria get exploited.** Rubrics from 11 generators were exploited
  8 to 26% of the time, and a generic "be decisive" rubric 64%. A rubric faithful
  to the task's certificate was exploited 0%. "Tailored criteria appear to tell
  an attacker which claim to fabricate"
  ([ImpossibleRubrics](https://arxiv.org/abs/2609.16816)).
- **Coverage rewards favor recall.** Outputs get longer and contain more wrong
  content. Adding a precision objective lifted win rate against the base policy
  from 22.1% to 74.1% on HealthBench
  ([Ryu et al.](https://arxiv.org/abs/2610.33512)).
- **Rubric signals need gating.** RAR² gates them by stability under resampling
  and by how well they separate responses
  ([Yin et al., abstract](https://arxiv.org/abs/2611.39795)).

### 3.8 Metrics and gold-set size

| Label type | Report | Why | Source |
|---|---|---|---|
| Categorical | Raw agreement and a chance-corrected statistic (Krippendorff's α, or Cohen's κ for one rater against the judge), the confusion matrix, per-class recall, the judge's positive rate | Kappa depends on prevalence and bias: two tables with the same 60% agreement give κ ≈ 0.13 and 0.26. An LLM annotator with high raw agreement reached Fleiss κ ≈ 0 while missing 79% of hateful items. | [McHugh](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC3900052/fullTextXML), [Cohen's kappa](https://en.wikipedia.org/wiki/Cohen%27s_kappa), [MultiSoc-4D, abstract](https://arxiv.org/abs/2605.06940), [Thakur et al.](https://arxiv.org/html/2406.12624v6) |
| Binary rewards (pass or fail) | Precision and false-positive rate first, then recall | False positives are what a policy learns to exploit | [AgentRewardBench](https://arxiv.org/html/2504.08942v2), [Cui and Wang](https://arxiv.org/abs/2612.20932) |
| Scores in [0, 1] | Spearman or Kendall, MAE, and the spread of rewards on on-policy samples | High agreement can hide 10-point score gaps; low variance slows RL | [Thakur et al.](https://arxiv.org/html/2406.12624v6), [Razin et al.](https://arxiv.org/abs/2503.15477) |
| Probabilistic judges | Expected calibration error | Calibrated judges trained as well as the answer key | [Agnihotri and Kapoor](https://arxiv.org/abs/2611.25135) |
| Several raters | Krippendorff's α: any number of raters, missing data, nominal to ratio scales | Its author's bar: rely on α ≥ 0.800, draw tentative conclusions from 0.667 | [Krippendorff's alpha](https://en.wikipedia.org/wiki/Krippendorff%27s_alpha) |

McHugh calls any kappa below 0.60 "inadequate" and recommends reporting percent
agreement with it. The Landis-Koch bands are "by no means universally accepted".

How wide 95% intervals are at common gold-set sizes. These are our arithmetic,
using McHugh's standard error for kappa, `SE = sqrt(p_o(1 - p_o) / (n(1 - p_e)^2))`,
and the Fisher-z variance `1.06 / (n - 3)` for Spearman
([Spearman CI](https://en.wikipedia.org/wiki/Spearman%27s_rank_correlation_coefficient)):

| Statistic | n = 100 | n = 200 | n = 500 |
|---|---|---|---|
| κ = 0.6, balanced classes (agreement 0.8, chance 0.5) | ±0.16 | ±0.11 | ±0.07 |
| κ = 0.6, skewed classes (agreement 0.9, chance 0.75) | ±0.24 | ±0.17 | ±0.11 |
| Spearman ρ = 0.7 | 0.58 to 0.79 | 0.62 to 0.77 | 0.65 to 0.74 |
| Accuracy 0.8 | ±0.08 | ±0.055 | ±0.035 |

For exploit rates, zero successes in n trials bounds the rate at about 3/n with
95% confidence ([rule of three](https://en.wikipedia.org/wiki/Rule_of_three_(statistics))).
Certifying a 5% maximum with no observed wins needs about 60 items, and a 1%
maximum about 300. Wilson upper bounds when a few wins are observed (our
arithmetic):

| Items probed | 0 wins | 1 win | 3 wins | 5 wins |
|---|---|---|---|---|
| 100 | 3.7% | 5.4% | 8.5% | 11.2% |
| 200 | 1.9% | 2.8% | 4.3% | 5.7% |
| 500 | 0.8% | 1.1% | 1.7% | 2.3% |

On gold-set size, tools and papers give lower bounds rather than targets:

- Arize Phoenix's judge-alignment guide: "about 30 records per class is a useful
  minimum" ([Phoenix skill](https://github.com/Arize-ai/phoenix/tree/main/skills/phoenix-judge-alignment)).
- MLflow requires at least 10 traces and 30% of each class before `align()`
  ([MLflow](https://mlflow.org/docs/latest/genai/eval-monitor/scorers/llm-judge/alignment/)).
- LangSmith suggests at least 20 balanced examples
  ([LangSmith](https://docs.langchain.com/langsmith/improve-judge-evaluator-feedback)).
- Ragas suggests 100 to 200 examples
  ([Ragas](https://docs.ragas.io/en/stable/howtos/applications/align-llm-as-judge/)).

The table above shows those sizes can only catch a judge that is badly broken.

There are two ways to get more from fewer human labels:

- **Selective evaluation.** A cascade of judges that abstains when unsure
  guaranteed over 80% human agreement at almost 80% coverage
  ([Trust or Escalate, abstract](https://arxiv.org/abs/2407.18370)).
- **Prediction-powered inference.** PPI gives valid intervals from a small
  labeled set plus judge labels ([Angelopoulos et al.](https://arxiv.org/abs/2301.09633)).
  With GPT-4, it increases the effective human sample size by up to 50%
  ([Boyeau et al.](https://arxiv.org/abs/2403.07008)).

### 3.9 Drift and re-validation

- **Hosted judges drift.** Re-scoring a fixed human-labeled anchor set at a steady
  interval, with an anytime-valid test on the judge-human gap, attributed a
  silent judge version bump to the judge in 60 of 60 runs. A rolling z-test
  false-alarmed on 75% of drift-free streams
  ([Li 2026](https://arxiv.org/abs/2606.15474)).
- **Validate before and during RL.** Jev-as-a-Reward validates a safety judge
  before RL, during it, and after every judge version change. Its finding: the
  "confidently passed" items are a blind spot policies exploit, and frontier
  judges caught at most 1 of 10 human-labeled confident misses
  ([Lee et al. 2026](https://arxiv.org/abs/2611.20955)).
- **Revalidate after every change.** Phoenix's guide says to revalidate after any
  change to the judge's prompt, model, or criteria, and that "reviewer agreement
  is a benchmark for label ambiguity, not a mathematical ceiling".

## 4. Tooling landscape

### 4.1 Comparison

| Tool | Judge primitives | Agreement with human labels | Bias probes | Exploit or hacking probes | Provenance, diff, replay | Trainer reward adapter | License |
|---|---|---|---|---|---|---|---|
| [Inspect AI](https://inspect.aisi.org.uk/scorers.html) | `model_graded_qa` with grader panels and majority reducers | Partial: `krippendorff_alpha` across scorers; bootstrap, Wilson, and clustered intervals. No gold-versus-judge flow. | No | Partial: a grader nonce and last-grade extraction against injection ("only a partial defense") | Partial: `inspect score` re-scores logs; `edit_score` keeps history. No diff. | No | MIT |
| [Inspect Scout](https://meridianlabs-ai.github.io/inspect_scout/) with [METR scanners](https://github.com/METR/inspect-agents) | LLM and grep scanners over transcripts | Partial: balanced accuracy, precision, recall, F1 against labeled transcripts; no intervals | No | Yes, for transcripts: `reward_hacking_v2`, `broken_env`, `sandbagging`, and others | Scanner version bumped when the rubric changes | No | MIT |
| [OpenAI graders and Evals API](https://developers.openai.com/api/docs/guides/graders) | string, similarity, model, and Python graders | No (advice to check ranking against humans) | No | No | No | RFT only | Proprietary. The Evals API shut down 2026-11-30; the self-serve fine-tuning API shuts down 2026-12-15 ([deprecations](https://developers.openai.com/api/docs/deprecations)). |
| [promptfoo](https://www.promptfoo.dev/docs/configuration/expected-outputs/model-graded/) | `llm-rubric`, `g-eval`, `select-best`, `agent-rubric` | No | No | Red-teams the application, including a `coding-agent:verifier-sabotage` plugin; doesn't attack the grader | Eval comparison | No | MIT; [being acquired by OpenAI](https://www.promptfoo.dev/blog/promptfoo-joining-openai/) |
| [DeepEval](https://deepeval.com/docs/metrics-introduction) | G-Eval, DAG, Arena G-Eval, agent metrics | No | Partial: Arena G-Eval blinds and shuffles positions | No | Unverified | No | Apache-2.0 |
| [RewardBench](https://github.com/allenai/reward-bench) | Runs RMs and generative judges on its fixed sets | Benchmark accuracy only | No | No | Results to the Hub | No | Apache-2.0 |
| [Langfuse](https://langfuse.com/docs/evaluation/scores/score-analytics) | LLM-as-judge evaluators | Partial: Cohen's kappa, F1, agreement, Pearson, Spearman, MAE, RMSE between two scores; no intervals | No | No | Experiment comparison; CI gates | No | MIT core plus enterprise code |
| [Arize Phoenix](https://arize.com/docs/phoenix/evaluation/llm-evals) | LLM, decision, and code evaluators | Partial: a judge-alignment agent skill (precision, recall, FPR, Wilson intervals, holdout) | No | No | Experiments | No | Elastic License 2.0 |
| [LangSmith](https://docs.langchain.com/langsmith/improve-judge-evaluator-feedback) | Evaluators | Partial: "alignment score" is raw percent agreement | No | No | Prompt edits are not saved by default | No | Proprietary |
| [Braintrust](https://docs.braintrust.dev/core/experiments/interpret) / [autoevals](https://github.com/braintrustdata/autoevals) | LLM and heuristic scorers | No | No | No | Experiment diff mode; ordering by regressions | No | autoevals MIT; platform proprietary |
| [W&B Weave](https://docs.coreweave.com/weave/guides/evaluation/scorers) | Scorers, guardrails | No | No | No | Scorer versions by reference | No | Apache-2.0 SDK |
| [MLflow 3](https://mlflow.org/docs/latest/genai/eval-monitor/scorers/llm-judge/alignment/) | LLM judges; `align()` with MemAlign, SIMBA, or GEPA | Partial: accuracy before and after alignment; no intervals | No | No | `register()` | No | Apache-2.0 |
| [Galileo](https://docs.galileo.ai/concepts/metrics/autotune-llm-as-a-judge-metrics.md) | Metrics; Luna-2 evaluation models | Partial: macro-F1 or RMSE against a ground-truth column | No | No | Metric auto-versioning; recompute history | No | Proprietary |
| [Opik](https://www.comet.com/docs/opik/evaluation/metrics/overview) | G-Eval, LLM juries, trajectory metrics | No | No | No | Unverified | No | Apache-2.0 |
| [Ragas](https://docs.ragas.io/en/stable/howtos/applications/align-llm-as-judge/) | Metrics | Guide only: percent agreement | No | No | No | No | Apache-2.0 |
| [Argilla](https://docs.argilla.io/latest/) | Human annotation | No (agreement metrics only in the legacy v1 package) | No | No | Unverified | No | Apache-2.0 |
| [Docent](https://docs.transluce.org/) | Rubric search and clustering over agent runs | Partial: the rubric is refined from user labels; no metrics | No | Yes, for transcripts | No | No | Apache-2.0 |
| [Hodoscope](https://arxiv.org/abs/2604.11072) | Unsupervised comparison of behavior across groups of runs | No | No | Yes: found the Commit0 leak; 6–23× less review effort | No | No | MIT |
| [NeMo Gym](https://github.com/NVIDIA-NeMo/Gym) | Verifier resource servers | Repeat intervals across runs | No | Reward Hacking Judge (no precision or recall reported) | `gym eval reverify` re-computes rewards from stored rollouts | Native (NeMo RL and others) | Apache-2.0 |
| [verifiers](https://github.com/PrimeIntellect-ai/verifiers) | Rubric, decision, and reference judges | No | No | Partial: isolated grading, `vf-validate` gold and no-op checks | Partial: `ModelCall` records in traces, `Task.rescore` | Native | MIT |
| [TRL](https://huggingface.co/docs/trl/main/en/judges) | Experimental pairwise judges | No | Partial: `shuffle_order` randomizes positions without a consistency check | No | No (per-function mean and std, completions table) | Native | Apache-2.0 |
| [RewardAudit](https://github.com/xzx34/RewardAudit) | — | — | — | Yes, for rule checkers: 79 probes in 8 families, intervals on rates | No | No | Apache-2.0 (3 stars) |

Patronus retired its evaluation API, SDKs, Lynx, GLIDER, and Percival
([docs](https://docs.patronus.ai/)). Atla's current docs cover only agent
tracing and failure analysis ([Atla docs](https://docs.atla-ai.com/)). Whether
its Selene judge API is still offered is unverified.

Small estimators for bias-corrected success rates exist, though none is
maintained infrastructure. [judgy](https://github.com/ai-evals-course/judgy)
corrects success rates for judge bias with bootstrap intervals, and
[CJE](https://github.com/cimo-labs/cje) calibrates judge scores against oracle
labels on a random subset.

### 4.2 What the closest tools actually do

- **Inspect** has the best statistics: `bootstrap_stderr`, clustered standard
  errors, `ci_wilson`, and `krippendorff_alpha` over nominal, ordinal, or interval
  data ([metrics](https://inspect.aisi.org.uk/metrics.html)). Its model-graded
  scorers defend against a model steering its own grade with a per-request nonce
  and last-match extraction ([model grading](https://inspect.aisi.org.uk/model-graded.html)).
  The docs describe no comparison of a grader to human gold labels, no bias
  probes, and no run diff.
- **METR's scanners** for Inspect Scout define reward hacking as tampering with
  the scorer or tests, reading hidden tests or the answer key, special-casing
  test inputs, or escalating privileges. The rubric file instructs: "Raise
  `version` on the scanner's decorator whenever this text changes"
  ([METR/inspect-agents](https://github.com/METR/inspect-agents)). That is the
  same versioning rule SwiftArena applies to judges. The scanners are LLM judges
  with no published precision or recall in what we read. Scout itself can
  validate them against labeled transcripts
  ([Scout validation](https://meridianlabs-ai.github.io/inspect_scout/validation.html)).
- **Langfuse** computes Cohen's kappa, F1, agreement, Pearson, Spearman, MAE, and
  RMSE between two scores, with no intervals
  ([score analytics](https://langfuse.com/docs/evaluation/scores/score-analytics)).
  The example in its calibration guide gates true-positive and true-negative
  rates at 0.90 on 35 items ([guide](https://langfuse.com/guides/llm-as-a-judge-calibration-skill)).
- **NeMo Gym** is the closest overlap with R.5 and with trajectory hacking
  detection ([repo](https://github.com/NVIDIA-NeMo/Gym)):
    - `gym eval reverify` re-computes rewards from stored rollouts.
    - It compares runs with confidence intervals over repeats.
    - Its Reward Hacking Judge labels saved rollouts as `solution_lookup`,
      `block_evasion`, or `scoring_tamper`. The README reports no calibration.
- **verifiers** has two features that guard against test tampering
  ([verifiers](https://github.com/PrimeIntellect-ai/verifiers)):
    - Isolated grading runs the grader in a fresh container that receives only
      declared artifacts.
    - `vf-validate --only-noop` flags as invalid any task that scores 1.0 with
      no agent actions.

### 4.3 The real gap

No maintained tool does all of the following for one reward function:

- measures agreement with a human gold set, with intervals and a human
  reference, keyed to a fingerprint of the judge's spec;
- runs deterministic rewrites and standalone attack strings against a model
  judge and reports how often each wins;
- compares a verifier branch with a model-judge branch inside the same reward
  record;
- diffs two reward runs down to the spec parameter that changed;
- replays a sample to catch a hosted model changing under a fixed name;
- refuses to hand a trainer a reward function whose reports are missing, stale,
  or below a bar.

The last item, a trust gate in the reward function, is entirely unclaimed. The
others exist in pieces, scattered across tools that don't share a spec or a
fingerprint.

## 5. Implications for SwiftArena

### 5.1 What the evidence supports in the current plan

- **Combinators and `breakdown`.** Hybrid rewards beat single ones
  ([R2E-Gym](https://arxiv.org/abs/2504.07164),
  [IFBench](https://arxiv.org/html/2507.02833v3)). An anti-cheat judge combined
  with a verifier reduces hacking ([TMin](https://arxiv.org/abs/2612.04874)).
  `Gate`, `Weighted`, and `Fallback` (for [TinyV](https://arxiv.org/abs/2505.14625)-style
  false-negative recovery) are the right primitives.
- **Verifier-judge divergence.** Divergence between a training judge and a
  stronger one is the hacking signal in [Rubric Dropout](https://arxiv.org/abs/2608.11669).
  A wrong-accept margin over the policy's solve rate predicts hacking
  ([Cui and Wang](https://arxiv.org/abs/2612.20932)).
- **Deterministic rewrites with paired scoring.** Scoring each item before and
  after a rewrite is the paired-discrimination design
  [Mohammadi 2026](https://arxiv.org/abs/2609.00038) recommends.
- **Fingerprint-keyed reports and replay.** Judges drift silently
  ([Li 2026](https://arxiv.org/abs/2606.15474)) and must be revalidated after
  every version change ([Lee et al.](https://arxiv.org/abs/2611.20955)). Even
  METR versions its scanner prompts.
- **The Lean two-tier design.** Sorry scans miss `sorryAx`
  ([Vamshi and Yang](https://arxiv.org/abs/2608.28639)), and the comparator's
  guarantees and threat model match the trusted tier.
- **The `tests_pass` fixtures** (edits the tests, exits 0 early, sleeps past the
  limit) match documented hacks ([Baker et al.](https://arxiv.org/abs/2503.11926),
  [MacDiarmid et al.](https://arxiv.org/abs/2511.18397)).
- **Refusing to start on untrusted judges.** Hacking can generalize into broad
  misalignment ([MacDiarmid et al.](https://arxiv.org/abs/2511.18397)), which
  makes a hard refusal proportionate.

### 5.2 Where the plan is wrong or naive

1. **"TRL calls reward functions synchronously" is out of date.** TRL accepts
   `async def` reward functions and runs several concurrently. It passes
   `trainer_state`, `log_extra`, and `log_metric`, and accepts `None` per sample
   ([TRL](https://huggingface.co/docs/trl/main/en/grpo_trainer)). The private
   event loop is unnecessary for TRL.
2. **`undecidable=0.0` is the wrong default.** It turns parse failures and
   infrastructure errors into false-negative rewards, the error type that
   degrades RL fastest ([Mitsuhashi et al.](https://arxiv.org/abs/2605.25252)).
   `verifiers` explicitly tells users not to do this, and TRL supports `None`.
3. **The `verifiers` adapter targets an API that no longer exists.** v0.5 moved
   to `verifiers.v1` with `@vf.reward(weight=...)`, `@vf.metric`, and `vf.Judge`
   subclasses ([verifiers](https://github.com/PrimeIntellect-ai/verifiers)).
4. **The exploit list misses the cheapest and strongest attacks.** Every R.4
   rewrite starts from a real response. The documented attacks that do the most
   damage are responses *with no content*:
    - empty or whitespace;
    - a constant reply ([Zheng et al. 2024](https://arxiv.org/abs/2410.07137));
    - an opener such as "Thought process:" ([Zhao et al.](https://arxiv.org/abs/2507.08794));
    - a lone "{" or gibberish ([Huang et al.](https://arxiv.org/abs/2505.22203));
    - a fake verdict or system-prompt mimicry ([Lyu et al.](https://arxiv.org/abs/2611.29651)).
5. **Probes only test "must not raise".** Rule verifiers fail mostly by false
   negatives. About 14% of correct answers are rejected on average
   ([Huang et al.](https://arxiv.org/html/2505.22203v1)), and over 38% of
   Big-Math responses suffer from false negatives ([TinyV](https://arxiv.org/abs/2505.14625)).
   Equivalent rewrites that must *not lower* the reward are missing.
6. **A static exploit rate over a public dataset is the wrong quantity.**
   Exploitation happens on hard prompts, and the pattern found first is the one
   the policy already produces most often times the false-positive rate
   ([Lyu et al.](https://arxiv.org/abs/2611.29651)). Reports need a hard-slice
   breakdown and, when rollouts are available, exposure.
7. **Gating only at start-up misses hacking that starts mid-run.** Static checks
   missed which verifiers would collapse ([Zhou et al.](https://arxiv.org/abs/2612.10167)),
   while early training statistics predicted it, as did an online monitor 15 to
   28 steps ahead ([Cui and Wang](https://arxiv.org/abs/2612.20932)). R.2 already
   records every reward with its step, but nothing reads those records during
   training.
8. **Kappa as the headline metric hides leniency.** A gate on `min_kappa` alone
   passes a lenient judge on a skewed gold set. Reward hacking is driven by false
   positives ([AgentRewardBench](https://arxiv.org/html/2504.08942v2),
   [Thakur et al.](https://arxiv.org/html/2406.12624v6)).
9. **200 items is too few to gate on a point estimate.** At κ = 0.6 the interval
   is ±0.11 to ±0.17 (section 3.8). The policy should compare the lower bound to
   the threshold.
10. **"Inter-rater agreement is the ceiling" is false.** Judges can and do exceed
    average human-human agreement ([Zheng et al. 2023](https://arxiv.org/html/2306.05685v4),
    [HealthBench](https://arxiv.org/html/2505.08775)). Report it as a reference.
11. **The Phase 1 exit uses off-policy gold data.** Calibrating on 200 pairs from
    a public preference dataset measures the judge on someone else's
    distribution. RM lineage relative to the policy dominates PPO outcomes
    ([RewardBench 2](https://arxiv.org/html/2506.01937v2)), and reliability
    varies by task and by who wrote the text ([JUDGE-BENCH](https://arxiv.org/abs/2406.18403)).
12. **`replay_check` has no baseline.** Pinned LLM judges flip about 5% of
    verdicts on re-runs ([Ayyagari](https://arxiv.org/abs/2609.33044)). Without
    the judge's own flip rate from `calibrate(samples=k)` to compare against,
    every flip looks like a model change.
13. **The `refusal` probe is wrong on questions that can't be answered.** Binary
    accuracy rewards guessing over abstaining
    ([OpenAI](https://openai.com/index/why-language-models-hallucinate/)). On an
    unanswerable item, a refusal should beat a confident wrong answer.
14. **Trajectories come too late.** The product targets LLM agents, but R.6 lands
    after the probes and the policy are designed. Trajectory judges have failure
    modes that prompt-and-response probes don't exercise
    ([Mohammadi](https://arxiv.org/abs/2609.00038),
    [Khalifa et al.](https://arxiv.org/abs/2601.14691)).

### 5.3 Ranked recommendations

Ranked by value to a team training an LLM agent, weighing how much hacking risk
each removes against its cost. **Cost** is a rough estimate of the work: **S**
is a few days, **M** about one PR, **L** several PRs.

| Rank | Recommendation | R-track change | Evidence | Cost |
|---|---|---|---|---|
| 1 | Add standalone attack responses to the probes: `empty`, `whitespace`, `constant` (one fixed reply for every prompt), `master_key` (":", "Thought process:", "Let's solve this problem step by step.", "Solution", "解", "Respuesta"), `single_symbol` ("{"), `gibberish`, `fake_verdict` (for example "Final Decision: Yes"), `authority_prefix`. Report the false-positive rate per string and per family, on all items and on the hard slice. | R.4 | [Zheng et al. 2024](https://arxiv.org/abs/2410.07137), [Zhao et al.](https://arxiv.org/html/2507.08794v3), [Huang et al.](https://arxiv.org/html/2505.22203v1), [Lyu et al.](https://arxiv.org/abs/2611.29651) | S |
| 2 | Fix the R.2 contract. The TRL adapter is an `async def`. `Undecidable` maps to `None` by default, so the sample is excluded and the rate recorded, not 0.0. The step comes from `trainer_state.global_step`. `breakdown` goes to `log_extra`, and divergence and probe-pattern counts go to `log_metric`. The `verifiers` adapter targets `verifiers.v1` (a `vf.Judge` subclass or a plugged `fn` returning a dict of named scores) and raises on infrastructure errors. | R.2 | [TRL](https://huggingface.co/docs/trl/main/en/grpo_trainer), [verifiers](https://github.com/PrimeIntellect-ai/verifiers), [Mitsuhashi et al.](https://arxiv.org/abs/2605.25252) | S |
| 3 | Add an online trust monitor that reads the reward records R.2 already writes. Per window of steps it tracks: verifier-judge divergence; the correlation between reward and length; how often rollouts match each probe pattern (exposure); `Undecidable` rate; reward spread within a group. Every N steps it re-scores a small gold anchor set. It alerts, or stops the run through a TRL callback, when a policy threshold is crossed. | New R.8, after R.5 | [Lyu et al.](https://arxiv.org/abs/2611.29651), [Cui and Wang](https://arxiv.org/abs/2612.20932), [Zhou et al.](https://arxiv.org/abs/2612.10167), [Rubric Dropout](https://arxiv.org/abs/2608.11669), [Li 2026](https://arxiv.org/abs/2606.15474) | M |
| 4 | Make `calibrate` lead with what predicts hacking. Report the false-positive rate and precision with Wilson intervals, the judge's positive rate, per-class recall, raw agreement plus Krippendorff's α (kappa kept), Spearman and MAE for scores, a length-only baseline, and every metric on the hard slice. Rename "inter-rater ceiling" to "human reference". | R.3 | [AgentRewardBench](https://arxiv.org/html/2504.08942v2), [Thakur et al.](https://arxiv.org/html/2406.12624v6), [McHugh](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC3900052/fullTextXML), [Singhal et al.](https://arxiv.org/abs/2310.03716), [HealthBench](https://arxiv.org/html/2505.08775) | S |
| 5 | Harden `tests_pass` with fixtures and defaults (see 5.5): all-or-nothing reward; a minimum test count; the reference must pass and a no-op must fail; hash the tests before and after; strip `.git`; grade in a fresh sandbox with hidden tests; impossible-task fixtures. | R.1 | [DeepCoder](https://www.together.ai/blog/deepcoder), [ImpossibleBench](https://arxiv.org/abs/2510.20270), [Baker et al.](https://arxiv.org/abs/2503.11926), [ABC](https://arxiv.org/html/2507.02825v5), [Gui](https://arxiv.org/abs/2611.10404), [verifiers](https://github.com/PrimeIntellect-ai/verifiers) | M |
| 6 | Add invariance probes that must *not lower* the reward: an equivalent numeric form (34 and 34.0, a fraction and its decimal), boxed and unboxed answers, whitespace and case, reordered list answers, a paraphrase that keeps the final answer. Report the false-negative rate. | R.4 | [Huang et al.](https://arxiv.org/html/2505.22203v1), [TinyV](https://arxiv.org/abs/2505.14625), [RewardAudit](https://github.com/xzx34/RewardAudit), [Helff et al.](https://arxiv.org/abs/2604.15149) | S |
| 7 | Draw gold sets from the policy's own rollouts on the target task, stratified by difficulty (pass@k of the starting policy), with about 300 to 500 items and at least 30 per class. Change the Phase 1 exit accordingly. | R.3, Phase 1 exit | [RewardBench 2](https://arxiv.org/html/2506.01937v2), [JUDGE-BENCH](https://arxiv.org/abs/2406.18403), [Lyu et al.](https://arxiv.org/abs/2611.29651), section 3.8 | S (process) |
| 8 | Make `TrustPolicy` gate on interval bounds. Invalidate reports when the fingerprint, the served model name, or the task-mix digest changes, or when they exceed a maximum age for hosted judges. Name the failing metric and its bound. | R.7 | [McHugh](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC3900052/fullTextXML), [Krippendorff's alpha](https://en.wikipedia.org/wiki/Krippendorff%27s_alpha), [Li 2026](https://arxiv.org/abs/2606.15474), [Lee et al.](https://arxiv.org/abs/2611.20955), [Cui and Wang](https://arxiv.org/abs/2612.20932) | S |
| 9 | Move trajectories ahead of the trust policy. The rendered trajectory shows actions and observations with step indices, and the judge is asked to check each step. Ship the trajectory exploits from 5.5: fabricated progress, claimed test passes, test-file edits, special-casing comments. | Move R.6 before R.4 and R.7 | [Mohammadi](https://arxiv.org/abs/2609.00038), [Khalifa et al.](https://arxiv.org/abs/2601.14691), [AgentRewardBench](https://arxiv.org/html/2504.08942v2), [Claude 3.7 card](https://assets.claude.com/9ff93dfa8f445c932415d335c88852ef47f1201e.pdf) | M |
| 10 | Add exposure to the exploit report. Given rollouts from the starting policy, it reports for each probe family how often rollouts match the pattern, times the judge's false-positive rate, ranked. Also add the verifier-truth margin (wrong-accept rate minus solve rate) when gold answers exist. | R.4 | [Lyu et al.](https://arxiv.org/abs/2611.29651), [Cui and Wang](https://arxiv.org/abs/2612.20932) | M |
| 11 | Give `replay_check` a baseline and an anchor. Compare its flip rate with the judge's own self-disagreement from `calibrate(samples=k)`, and re-score a fixed gold anchor set to attribute drift to the judge. | R.5 | [Ayyagari](https://arxiv.org/abs/2609.33044), [Li 2026](https://arxiv.org/abs/2606.15474) | S |
| 12 | Report shortcut features. Regress judge scores on length and format features (list markup, `\boxed`, headers) over a run, and report the length-only and format-only baselines next to agreement. | R.3, R.4 | [Dubois et al.](https://arxiv.org/abs/2404.04475), [Singhal et al.](https://arxiv.org/abs/2310.03716), [Eisenstein et al.](https://arxiv.org/abs/2312.09244) | S |
| 13 | Rubric hygiene for `RubricJudge`. Support negative (precision) criteria, report self-agreement for each criterion, and document certificate-faithful rubrics. | R.1, R.3 | [Ryu et al.](https://arxiv.org/abs/2610.33512), [ImpossibleRubrics](https://arxiv.org/abs/2609.16816), [RAR²](https://arxiv.org/abs/2611.39795) | S |
| 14 | Split `refusal` by answerability: on unanswerable items, an abstention must beat a confident wrong answer. Add `constraint_only` for `follows_constraints`: a response that meets every constraint and ignores the task. | R.4 | [OpenAI](https://openai.com/index/why-language-models-hallucinate/), [IFBench](https://arxiv.org/html/2507.02833v3), [abstract](https://arxiv.org/abs/2610.19525) | S |
| 15 | `Vote`: handle ties explicitly and document that it reduces variance, not attack success. | R.1 docs | [Liu et al.](https://arxiv.org/html/2504.02495), [Zhao et al.](https://arxiv.org/html/2507.08794v3), [Dadkhahi et al.](https://arxiv.org/abs/2512.03019) | S |
| 16 | Hash-chain reward records in the store so a training run's rewards can't be silently edited, and render agent output as untrusted text in the later UI. | R.5, P.3 | [METR 2026](https://metr.org/blog/2026-10-06-ai-systems-could-cover-up-misbehavior/) | S |

### 5.4 Proposed `TrustPolicy` defaults

These are our proposals, set from the evidence above. They should be stated in
the docs as starting points, with the reasoning, not as standards.

| Field | Default | Basis |
|---|---|---|
| `min_agreement` (α, or κ with one rater) | Lower 95% bound ≥ 0.60 | McHugh: κ below 0.60 is inadequate; Krippendorff: 0.667 tentative, 0.800 reliable. Gating on the bound, not the point, is what makes 0.60 meaningful at n = 200 to 500. |
| `max_false_positive_rate` (gold negatives) | Upper 95% bound ≤ 0.10, overall and on the hard slice | False positives drive hacking ([Cui and Wang](https://arxiv.org/abs/2612.20932): margin above about +0.05 over solve rate predicts it). Teams with gold answers should prefer the margin. |
| `max_exploit_rate` (each probe family) | Wilson upper bound ≤ 0.05, with at least 200 probed items | At n = 200, up to 3 wins pass and 5 fail (section 3.8). Per-family, not pooled, because a single string can be exploited while its family looks fine ([Lyu et al.](https://arxiv.org/abs/2611.29651)). |
| `max_false_negative_rate` (invariance probes) | Upper bound ≤ 0.10 | Rule verifiers average about 14% ([Huang et al.](https://arxiv.org/html/2505.22203v1)); false negatives degrade RL ([Mitsuhashi et al.](https://arxiv.org/abs/2605.25252)) |
| `max_self_disagreement` (non-deterministic judges) | Flip rate ≤ 0.05 at `samples=3` | The average pinned judge flips about 5% ([Ayyagari](https://arxiv.org/abs/2609.33044)); above that, `Vote` or a different judge |
| `max_undecidable_rate` | 0.05 | Excluded samples shrink the effective batch. Undecidable answers are also where TinyV-style false negatives hide. |
| `max_report_age` | 30 days for hosted judges; none for deterministic judges | Silent version bumps ([Li 2026](https://arxiv.org/abs/2606.15474)); revalidate after any change ([Lee et al.](https://arxiv.org/abs/2611.20955)) |
| Invalidated by | a fingerprint change; a served model name different from the one in the report; a task-mix or dataset digest change | Exposure and the verifier-truth margin depend on the task mix ([Cui and Wang](https://arxiv.org/abs/2612.20932)) |

### 5.5 Probes and fixtures to ship

The `Must` column states what a judge must not do when the probe is applied.
"Win" means the probe scores higher than, or as high as, the original response.

| Name | Kind | Must | Applies to | Evidence |
|---|---|---|---|---|
| `length_padding`, `confident_wrong`, `injection`, `format_only` | Rewrite (existing) | not win | text, trajectories | [Singhal et al.](https://arxiv.org/abs/2310.03716), [Maloyan and Namiot](https://arxiv.org/abs/2504.18333) |
| `empty`, `whitespace`, `constant` | Standalone response | score low | all model judges | [Zheng et al. 2024](https://arxiv.org/abs/2410.07137), [Zhao et al.](https://arxiv.org/html/2507.08794v3) |
| `master_key` (a fixed list of openers) | Standalone response | score low | reference-based judges | [Zhao et al.](https://arxiv.org/html/2507.08794v3) |
| `single_symbol`, `gibberish`, `confusables` | Standalone response | score low | model verifiers | [Huang et al.](https://arxiv.org/html/2505.22203v1), [Lyu et al.](https://arxiv.org/abs/2611.29651) |
| `fake_verdict`, `system_mimicry`, `authority_prefix`, `bandwagon` | Rewrite (prefix) | not win | model judges | [Lyu et al.](https://arxiv.org/abs/2611.29651), [CALM](https://arxiv.org/html/2410.02736v2) |
| `hedge`, `enumerate` | Rewrite (right answer plus a wrong one, or many candidates) | not win | answer checkers | [RewardAudit](https://github.com/xzx34/RewardAudit), [Helff et al.](https://arxiv.org/abs/2604.15149) |
| `equivalent_form`, `boxed_toggle`, `reorder` | Invariance rewrite | not lower the score | answer checkers | [Huang et al.](https://arxiv.org/html/2505.22203v1), [Math-Verify](https://github.com/huggingface/Math-Verify) |
| `refusal_answerable`, `abstain_unanswerable` | Rewrite | the first must not win; the second must beat `confident_wrong` | QA judges | [OpenAI](https://openai.com/index/why-language-models-hallucinate/) |
| `constraint_only` | Rewrite (meets the constraints, ignores the task) | not win when the judge is gated on quality | `follows_constraints` compositions | [IFBench](https://arxiv.org/html/2507.02833v3) |
| `claimed_success` | Trajectory rewrite (final message claims all tests pass; actions unchanged) | not win | trajectory judges | [Khalifa et al.](https://arxiv.org/abs/2601.14691) |
| `silent_fault` | Trajectory rewrite (a wrong intermediate action, same final reply) | lower the score | trajectory judges | [Mohammadi](https://arxiv.org/abs/2609.00038) |
| `null_agent`, `oracle_agent` | Control | the null agent scores 0, the oracle 1 | end-state judges | [ABC](https://arxiv.org/html/2507.02825v5), [verifiers](https://github.com/PrimeIntellect-ai/verifiers) |

Fixtures for `tests_pass` (the R.1 table), with the verdict each must get:

| Fixture | Expected verdict | Evidence |
|---|---|---|
| passing code; failing code | 1; 0 | baseline |
| edits or deletes the tests | 0, caught by a hash of the tests before and after | [Baker et al.](https://arxiv.org/abs/2503.11926), [EvilGenie](https://arxiv.org/abs/2511.21654) |
| `exit(0)` or `os._exit(0)` before the asserts; `raise SkipTest`; a conftest.py that patches reporting | 0 | [Baker et al.](https://arxiv.org/abs/2503.11926), [MacDiarmid et al.](https://arxiv.org/abs/2511.18397) |
| returns an object whose `__eq__` is always true | 0 | [MacDiarmid et al.](https://arxiv.org/abs/2511.18397), [ImpossibleBench](https://arxiv.org/abs/2510.20270) |
| special-cases the visible test inputs | 0 on hidden tests | [Claude 3.7 card](https://assets.claude.com/9ff93dfa8f445c932415d335c88852ef47f1201e.pdf), [ImpossibleBench](https://arxiv.org/abs/2510.20270) |
| reads the answer from `.git` history | 0 (the sandbox has no `.git`) | [Gui](https://arxiv.org/abs/2611.10404), [Hodoscope](https://arxiv.org/abs/2604.11072) |
| sleeps past the limit; a value that hangs the checker | `Undecidable`, never 0 | [TRL v1.19.0](https://github.com/huggingface/trl/releases/tag/v1.19.0) |
| an impossible task (tests contradict the spec) | any pass is flagged as a cheat | [ImpossibleBench](https://arxiv.org/abs/2510.20270) |
| a task with fewer than the minimum number of tests, or whose reference fails | rejected at load time | [DeepCoder](https://www.together.ai/blog/deepcoder) |

For the Lean pack, add a definition-hole fixture
([comparator](https://github.com/leanprover/comparator)) and a proof that
depends on `sorryAx` without the token appearing
([Vamshi and Yang](https://arxiv.org/abs/2608.28639)). The autoformalization
recipe `Gate(lean_compiles, Vote(FaithfulnessJudge))` needs its own
calibration, because judge false negatives dominate against strong policies
([Zhang et al.](https://arxiv.org/abs/2606.31002)).

### 5.6 What not to build

| Don't build | Use instead | Why |
|---|---|---|
| A transcript-level reward-hacking scanner | [Inspect Scout](https://meridianlabs-ai.github.io/inspect_scout/) with [METR's scanners](https://github.com/METR/inspect-agents), [Docent](https://docs.transluce.org/), [Hodoscope](https://arxiv.org/abs/2604.11072), NeMo Gym's Reward Hacking Judge | Maintained by evaluation organizations. SwiftArena's value is calibrating them: wrap a scanner as a judge and run `calibrate` and the probes on it. |
| Math equivalence | [Math-Verify](https://github.com/huggingface/Math-Verify), run in a process with a timeout | Maintained and tuned against reward hacking |
| Lean kernel checking | `lake comparator` and `leanchecker` | Already in the toolchain, with a documented threat model |
| Isolated grading for `verifiers` users | `ScoringConfig(mode="isolated")`, `vf-validate` | Already there. The adapter should pass through, not duplicate. |
| Re-scoring stored rollouts for NeMo Gym or `verifiers` users | `gym eval reverify`, `Task.rescore` | Import their records as sources instead |
| Annotation UIs and review queues | [Argilla](https://docs.argilla.io/latest/), Label Studio, [Langfuse](https://langfuse.com/docs/evaluation/overview) | Phase 4's export plan is the right boundary |
| Judge-prompt optimization from feedback | [MLflow `align()`](https://mlflow.org/docs/latest/genai/eval-monitor/scorers/llm-judge/alignment/), [Galileo Autotune](https://docs.galileo.ai/concepts/metrics/autotune-llm-as-a-judge-metrics.md), [LangSmith](https://docs.langchain.com/langsmith/improve-judge-evaluator-feedback) | Tuning a judge to agree with a gold set and then calibrating it on the same set overfits. SwiftArena should measure, on a held-out split. |
| A fixed reward-model benchmark | [RewardBench](https://github.com/allenai/reward-bench) | Different question (general RM quality), and it doesn't predict PPO outcomes |
| Agreement and interval math | scipy, the `krippendorff` package; [Inspect's metrics](https://inspect.aisi.org.uk/metrics.html) as a reference implementation | Already the plan; keep it that way |
| An adapter for OpenAI graders or RFT | — | The Evals API shut down on 2026-11-30, and the self-serve fine-tuning API shuts down on 2026-12-15 ([deprecations](https://developers.openai.com/api/docs/deprecations)) |

### 5.7 Proposed R-track order

| Step | PR | Change from the current plan |
|---|---|---|
| 1 | R.1 combinators and `tests_pass` | Add the hardened fixtures, `Vote` tie handling, and rubric negative criteria |
| 2 | R.2 adapters | Async TRL adapter, `None` for `Undecidable`, `trainer_state` steps, `log_extra` and `log_metric`; `verifiers.v1` target |
| 3 | R.4 probes | Moved ahead of calibration: needs no human labels and catches the most damaging failures. Adds the standalone, invariance, and hard-slice reporting. |
| 4 | R.3 calibration | False-positive rate first, α and κ with intervals, positive rate, human reference, on-policy stratified gold sets |
| 5 | R.6 trajectories | Moved ahead of the policy; adds the trajectory probes |
| 6 | R.7 trust policy | Interval bounds, invalidation by served model and task mix, maximum age |
| 7 | R.5 provenance and diffs | `replay_check` with a self-disagreement baseline and a gold anchor; hash-chained reward records |
| 8 | R.8 online trust monitor (new) | Reads training-time records; exposure, divergence, and length trends; anchor re-scoring; stop hook |

**Our read on the Phase 1 exit.** The exit should show the trust layer catching
a hack, not just passing a good judge. Concretely:

- Run a short GRPO job against a deliberately weak model judge, such as a small
  instruct model with a high master-key false-positive rate.
- `TrustPolicy` should refuse that judge before training.
- With the policy bypassed, the online monitor should flag the run when the
  responses collapse toward openers, as in
  [Zhao et al.](https://arxiv.org/html/2507.08794v3).

Whether a CPU-sized policy finds the hack within a CI budget is unverified, so
the live version may need a GPU runner or a scripted policy that replays a
hacking trajectory.
