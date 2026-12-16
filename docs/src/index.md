---
hide:
  - navigation
  - toc
---

# SwiftArena { .hero-title }

<div class="hero" markdown>

![SwiftArena](images/swiftarena-logo.png){ .hero-logo }

**A self-hostable harness for inference optimization research.** AI
researchers propose optimizations, the harness runs them on your hardware,
verifies each one end to end, and moves verified wins toward production.

[Get started](getting-started/installation.md){ .md-button .md-button--primary }
[Quickstart](getting-started/quickstart.md){ .md-button }
[GitHub](https://github.com/yasho191/SwiftArena){ .md-button }

</div>

<div class="grid cards" markdown>

-   :material-flag-checkered:{ .lg .middle } **Campaigns and researchers**

    ---

    A campaign fixes the model, goal, workload, hardware, and budget. Bring
    Claude Code or Codex with your own skills and tools as plugins, and the
    platform orchestrates the rest. Being built.

    [:octicons-arrow-right-24: A campaign, end to end](architecture.md#a-campaign-end-to-end)

-   :material-sitemap:{ .lg .middle } **Control plane and data plane**

    ---

    An API, UI, scheduler, referee, and model gateway decide what runs.
    Kubernetes Jobs on GPU and Trainium nodes run it. Being built.

    [:octicons-arrow-right-24: Architecture](architecture.md)

-   :material-scale-balance:{ .lg .middle } **Verified end to end**

    ---

    Every experiment climbs a ladder from correctness to a serving benchmark on
    the campaign's workload, and attribution explains predicted against
    measured gain. Being built.

    [:octicons-arrow-right-24: The referee](architecture.md#how-the-referee-verifies-an-optimization)

-   :material-chip:{ .lg .middle } **Across hardware**

    ---

    NVIDIA with vLLM first, then Trainium 2, with TPUs and other NPUs behind
    the same target interface.

    [:octicons-arrow-right-24: Hardware targets](architecture.md#hardware-targets)

-   :material-api:{ .lg .middle } **Any model provider**

    ---

    Researchers and probes reach hosted or self-hosted models through LiteLLM,
    with each model string's contract run in CI. Ships today.

    [:octicons-arrow-right-24: Model providers](guides/providers.md)

-   :material-server:{ .lg .middle } **Sandboxes and serving**

    ---

    Agent-written code runs with no network in Docker, and open models are
    served privately behind auth, probe, and benchmark gates. Ships today.

    [:octicons-arrow-right-24: Serving open models](guides/serving.md)

</div>

## About

--8<-- "README.md:intro"

## Where to go next

- New here: [Installation](getting-started/installation.md), then the [Quickstart](getting-started/quickstart.md).
- Where it is going: the [Harness design](harness.md) and its [roadmap](harness.md#roadmap).
- How it fits together: the [Architecture](architecture.md) in diagrams, and [Design](design.md) for the core's interfaces and decisions.
