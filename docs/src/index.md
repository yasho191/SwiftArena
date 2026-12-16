---
hide:
  - navigation
  - toc
---

# SwiftArena { .hero-title }

<div class="hero" markdown>

![SwiftArena](images/swiftarena-logo.png){ .hero-logo }

**A self-hostable referee for AI-proposed inference optimizations, under
construction.** Today it ships the core: model calls through LiteLLM, a Docker
sandbox with no network, and gated serving of open models.

[Get started](getting-started/installation.md){ .md-button .md-button--primary }
[Quickstart](getting-started/quickstart.md){ .md-button }
[GitHub](https://github.com/yasho191/SwiftArena){ .md-button }

</div>

<div class="grid cards" markdown>

-   :material-scale-balance:{ .lg .middle } **The referee, being built**

    ---

    Agents propose optimizations, and a referee measures each one against its
    baseline on the same hardware. Read the design and its roadmap.

    [:octicons-arrow-right-24: Harness design](harness.md)

-   :material-api:{ .lg .middle } **Any model provider**

    ---

    Hosted or self-hosted, through LiteLLM, with each model string's contract
    run in CI and the LiteLLM version it passed on.

    [:octicons-arrow-right-24: Model providers](guides/providers.md)

-   :material-shield-lock:{ .lg .middle } **Sandboxes**

    ---

    Run agent-written code with no network on Docker.

    [:octicons-arrow-right-24: Sandboxes](guides/sandboxes.md)

-   :material-server:{ .lg .middle } **Serving open models**

    ---

    Serve open models on your own GPU, private by default, gated by an auth
    check, a structured call, and a benchmark.

    [:octicons-arrow-right-24: Serving open models](guides/serving.md)

-   :material-puzzle:{ .lg .middle } **One template per connector**

    ---

    A new backend, sandbox, or deploy target fills in a few hooks and passes
    its family's contract suite.

    [:octicons-arrow-right-24: Writing a connector](connectors.md)

</div>

## About

--8<-- "README.md:intro"

## Where to go next

- New here: [Installation](getting-started/installation.md), then the [Quickstart](getting-started/quickstart.md).
- Where it is going: the [Harness design](harness.md) and its [roadmap](harness.md#roadmap).
- How the core fits together: [Architecture](architecture.md) in diagrams, [Design](design.md) for the interfaces and decisions.
