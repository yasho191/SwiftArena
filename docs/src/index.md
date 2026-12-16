---
hide:
  - navigation
  - toc
---

# SwiftArena { .hero-title }

<div class="hero" markdown>

![SwiftArena](images/swiftarena-logo.png){ .hero-logo }

**A reward layer for RL on LLM agents.** Rewards from code judges and LLM
judges, on record and checked before your trainer optimizes against them.

[Get started](getting-started/installation.md){ .md-button .md-button--primary }
[Quickstart](getting-started/quickstart.md){ .md-button }
[GitHub](https://github.com/yasho191/SwiftArena){ .md-button }

</div>

<div class="grid cards" markdown>

-   :material-scale-balance:{ .lg .middle } **Judges and rewards**

    ---

    Score model outputs with code judges, rubric judges, and classifiers, and
    mix them in one record.

    [:octicons-arrow-right-24: Judges and rewards](guides/judges.md)

-   :material-database-sync:{ .lg .middle } **Labeling datasets**

    ---

    Label millions of items with bounded concurrency. A crashed run resumes
    where it stopped.

    [:octicons-arrow-right-24: Labeling datasets](guides/datasets.md)

-   :material-api:{ .lg .middle } **Any model provider**

    ---

    Hosted or self-hosted, through LiteLLM, with each model string's contract
    run in CI and the LiteLLM version it passed on.

    [:octicons-arrow-right-24: Model providers](guides/providers.md)

-   :material-shield-lock:{ .lg .middle } **Sandboxes**

    ---

    Run agent-written code with no network on Docker, Modal, or AWS Fargate.

    [:octicons-arrow-right-24: Sandboxes](guides/sandboxes.md)

-   :material-server:{ .lg .middle } **Serving open models**

    ---

    Serve open models on your own GPU, private by default, gated by an auth
    check, a structured call, and a benchmark.

    [:octicons-arrow-right-24: Serving open models](guides/serving.md)

-   :material-puzzle:{ .lg .middle } **One template per connector**

    ---

    A new backend, source, store, sandbox, or deploy target fills in a few
    hooks and passes its family's contract suite.

    [:octicons-arrow-right-24: Writing a connector](connectors.md)

</div>

## About

--8<-- "README.md:intro"

## Where to go next

- New here: [Installation](getting-started/installation.md), then the [Quickstart](getting-started/quickstart.md).
- How it fits together: [Architecture](architecture.md) in diagrams, [Design](design.md) for the interfaces and decisions.
- What ships next: the [Roadmap](roadmap.md), PR by PR.
