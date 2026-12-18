---
hide:
  - navigation
  - toc
---

<div class="hero" markdown>

# SwiftArena { .hero-title }

<p class="hero-lede">A self-hostable harness for inference optimization research.</p>

AI researchers propose optimizations, the harness runs them on your hardware,
verifies each one end to end, and moves verified wins toward production.

[Get started](getting-started/installation.md){ .md-button .md-button--primary }
[Quickstart](getting-started/quickstart.md){ .md-button }
[GitHub](https://github.com/yasho191/SwiftArena){ .md-button }

</div>

<div class="ticker">
  <div><strong>2</strong><span>Verification axes: accuracy and performance</span></div>
  <div><strong>7</strong><span>Evaluation stages, static to confirm</span></div>
  <div><strong>6</strong><span>AIPerf accuracy datasets an evaluator can use</span></div>
  <div><strong>2</strong><span>Goals: capacity within latency SLOs, or peak throughput</span></div>
  <div><strong>5</strong><span>Accelerators: H100, H200, B200, L40S, Trainium 2</span></div>
</div>

<div class="grid cards" markdown>

-   :material-flag-checkered:{ .lg .middle } **Campaigns and researchers**

    ---

    A campaign fixes the model, goal, workload, hardware, and budget. Bring
    Claude Code or Codex with your own skills and tools as plugins, and the
    platform orchestrates the rest. The campaign API is built; researcher
    sessions are being built.

    [:octicons-arrow-right-24: A campaign, end to end](architecture.md#a-campaign-end-to-end)

-   :material-sitemap:{ .lg .middle } **Control plane and data plane**

    ---

    An API, UI, scheduler, evaluator service, and model gateway decide what runs. Model
    deployments and evaluators on Amazon EKS run it, and reports land in S3.
    The API, the manifest checks, and the S3 store are built; the rest is being
    built.

    [:octicons-arrow-right-24: Architecture](architecture.md)

-   :material-scale-balance:{ .lg .middle } **Verified end to end**

    ---

    Every experiment is measured on two axes by the campaign's evaluator: an
    accuracy eval on one of AIPerf's datasets, within an allowed drop, and a
    minimum gain in performance. Evaluators are defined; the stages are being
    built.

    [:octicons-arrow-right-24: The evaluators](architecture.md#how-the-evaluators-verify-an-optimization)

-   :material-chip:{ .lg .middle } **Across hardware**

    ---

    NVIDIA GPUs on EC2 with vLLM first, then Trainium 2 on Trn2, with
    Inferentia 2 behind the same target interface.

    [:octicons-arrow-right-24: Hardware targets](architecture.md#hardware-targets)

-   :material-speedometer:{ .lg .middle } **Measured with AIPerf**

    ---

    NVIDIA's AIPerf runs the benchmarks and the accuracy evals: seeded,
    fixed-length traffic across a concurrency sweep or at one rate, and a grade for every item. The deploy
    gate's benchmark uses it today. Being built for the evaluators.

    [:octicons-arrow-right-24: Two axes](harness.md#two-axes)

-   :material-kubernetes:{ .lg .middle } **Kubernetes-native**

    ---

    Every task runs as pods on Amazon EKS, inside a VPC whose AWS services are
    reached only through VPC endpoints. Candidate code runs in pods with no
    network at all.

    [:octicons-arrow-right-24: Security](harness.md#security)

</div>

## About

--8<-- "README.md:intro"

## Where to go next

- New here: [Installation](getting-started/installation.md), then the [Quickstart](getting-started/quickstart.md).
- Where it is going: the [Harness design](harness.md) and its [roadmap](harness.md#roadmap).
- How it fits together: the [Architecture](architecture.md) in diagrams, and [Design](design.md) for the package's interfaces and decisions.
