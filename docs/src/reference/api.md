# API

`swiftarena.api` is the layer above the harness: the harness never imports it,
and the core imports neither. Its task routes serve the trusted pods of a task;
on one machine, `TaskServer` serves them on one Unix socket per pod.

::: swiftarena.api

::: swiftarena.api.routes.tasks

::: swiftarena.api.sockets
