# Executors and workers

An executor launches a task's pods, and checks every rendered manifest against
the rules of each pod's class before anything is created. The Kubernetes
manifests are rendered and read back here; the executor that creates them comes
next in K.1. The worker is what each pod runs, and the `swiftarena` command
starts it.

::: swiftarena.executors.records

::: swiftarena.executors.base

::: swiftarena.executors.kubernetes

::: swiftarena.worker

::: swiftarena.cli
