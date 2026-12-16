# Sandboxes

A sandbox runs untrusted code, such as a script or a patch that an agent wrote,
with no network and under limits. This page shows how to run a job, set its
limits, keep a session open for several commands, and run jobs on Docker.

## Run a job

A `Job` is a command to run in a fresh session. It names an image pinned by
digest, the command as a list of arguments, the files to write under
`/workspace`, its stdin, and its `Limits`. `Sandbox.run` opens the session,
writes the files, runs the command, destroys the session, and returns a
`JobResult`.

The examples on this page use `ScriptedSandbox` from `swiftarena.testing`. It
runs nothing: each command replays a `ScriptedResult`, so the examples run
offline. With `DockerSandbox`, from [Run jobs on Docker](#run-jobs-on-docker),
the code is the same.

```python
import asyncio

from swiftarena import Job
from swiftarena.testing import ScriptedResult, ScriptedSandbox

PYTHON = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
SOLUTION = b"def add(a, b):\n    return a + b\n"
CHECK = b"from solution import add\n\nassert add(2, 2) == 4\nprint('ok')\n"

sandbox = ScriptedSandbox([ScriptedResult(stdout="ok\n")])
job = Job(PYTHON, ["python", "check.py"], files={"solution.py": SOLUTION, "check.py": CHECK})
result = asyncio.run(sandbox.run(job))
print(result.exit_code, result.stdout, result.timed_out)
```

```text
0 b'ok\n' False
```

`JobResult` holds the `exit_code`, `stdout` and `stderr` as bytes, and the
wall time in `seconds`. A command that fails is a result, not an error: it
returns its non-zero exit code. `command` must be a list of arguments. A single
string raises `ValueError`.

The exit code and the output come from the provider, never from a file the job
wrote. The job still controls what it prints, so a judge that reads its output
must treat that output as untrusted.

## Pin the image by digest

A sandbox refuses an image that isn't pinned by digest, because a tag can move
between two runs, and a resumed run could then mix results from two
environments. The refusal is a `SandboxError`, which is not retried:

```python
from swiftarena import SandboxError

try:
    asyncio.run(sandbox.run(Job("python:3.12-slim", ["python", "-V"])))
except SandboxError as error:
    print(error)
```

```text
image 'python:3.12-slim' is not pinned by digest; use a reference such as python:3.12-slim@sha256:<digest>, so a moved tag can't change what runs
```

To find the digest of an image you pulled:

```bash
docker pull python:3.12-slim
docker image inspect --format '{{index .RepoDigests 0}}' python:3.12-slim
```

The second command prints `python@sha256:<digest>`, which works as an image
reference as it is. An image you build yourself is pinned by its id,
`sha256:<id>`, which `docker build --quiet` prints.

Jobs have no network, so a job can't install packages. Build its dependencies
into the image.

## Set limits

`Limits` sets what a session may use. The defaults are 1 CPU, 2048 MB of
memory, 60 seconds per command, and 1 MiB of output kept per stream.

A command that runs past `timeout_s` returns a result with `timed_out` true, no
exit code, and the output it printed before the deadline. The sandbox waits a
little longer than `timeout_s`, by its `timeout_grace_s`, for the provider to
start and stop the command: 2 seconds on Docker.

```python
from swiftarena import Limits

slow = ScriptedSandbox([ScriptedResult(stdout="started\n", seconds=5.0)])
job = Job(
    PYTHON,
    ["python", "-c", "print('started', flush=True)\nwhile True: pass"],
    limits=Limits(timeout_s=0.1),
)
result = asyncio.run(slow.run(job))
print(result.timed_out, result.exit_code, result.stdout)
```

```text
True None b'started\n'
```

Output past `output_bytes` is dropped while the command runs on. Nothing marks
the cut, so a stream exactly `output_bytes` long may have been truncated:

```python
loud = ScriptedSandbox([ScriptedResult(stdout="x" * 100 + "\n")])
job = Job(PYTHON, ["python", "-c", "print('x' * 100)"], limits=Limits(output_bytes=10))
print(asyncio.run(loud.run(job)).stdout)
```

```text
b'xxxxxxxxxx'
```

Each stream is kept in an `OutputCapture`, which a sandbox's `_exec` hook
writes into, as [Writing a connector](../connectors.md#sandbox) shows.

Docker applies `cpus` and `memory_mb` as hard limits with no swap.

## Keep a session open

`Sandbox.session` opens one session for several commands. Its files and
processes persist between `exec` calls until the `async with` block ends. The
session is then destroyed, however the block ends.

```python
from swiftarena import JobResult

warm = ScriptedSandbox([ScriptedResult(), ScriptedResult(stdout="ok\n")])


async def compile_then_check() -> tuple[JobResult, JobResult]:
    async with warm.session(PYTHON, Limits(timeout_s=30)) as session:
        await session.write({"solution.py": SOLUTION, "check.py": CHECK})
        compiled = await session.exec(["python", "-m", "py_compile", "solution.py"])
        checked = await session.exec(["python", "check.py"])
    return compiled, checked


compiled, checked = asyncio.run(compile_then_check())
print(compiled.exit_code, checked.exit_code, checked.stdout)
```

```text
0 0 b'ok\n'
```

A session refuses more work with `RuntimeError` in three cases:

- A command timed out. The provider may still be running it, so open a new
  session.
- The session already ran its one command, on a sandbox that allows one per
  session.
- The `async with` block has ended.

`run` reruns a whole job in a new session after a transient error. A session is
never rerun, because its state can't be replayed, so an error inside the block
reaches your code.

## Handle errors

A sandbox raises two errors, and both are `ItemError`s, so a dataset run records
the item as failed and moves on:

- `TransientSandboxError` may succeed on a retry: the provider is out of
  capacity, or the session was lost. `run` reruns the job under the sandbox's
  `retry` policy, a `RetryPolicy` as for
  [backends](providers.md#retry-failed-calls).
- `SandboxError` won't: an unpinned image, an image that can't be pulled, a job
  the provider rejects, or a file path outside `/workspace`.

A path must be relative and stay inside `/workspace`, so a bad file name that an
agent chose fails its item instead of the run:

```python
try:
    asyncio.run(sandbox.run(Job(PYTHON, ["python", "check.py"], files={"../check.py": CHECK})))
except SandboxError as error:
    print(error)
```

```text
file path '../check.py' must be relative and stay inside /workspace
```

When a session can't be destroyed, the sandbox raises a `SandboxError` that
names the session it may have left behind. It doesn't rerun the job, because a
rerun would leave a second session behind.

## Cap concurrent sessions

`max_sessions`, 4 by default, caps how many sessions one sandbox has open at
once in each event loop. Jobs past the cap wait for a slot. The cap is
independent of a dataset run's concurrency, so it bounds cost however many
items are in flight.

```python
capped = ScriptedSandbox([ScriptedResult(seconds=0.01)], max_sessions=2)


async def run_six() -> list[JobResult]:
    return await asyncio.gather(*(capped.run(Job(PYTHON, ["true"])) for _ in range(6)))


print(len(asyncio.run(run_six())), capped.peak_sessions)
```

```text
6 2
```

`max_sessions` and `retry` are runtime settings, so changing them doesn't
change the sandbox's spec fingerprint.

## Run jobs on Docker

`DockerSandbox` drives the `docker` CLI, which must be on `PATH`. It reaches
the local daemon, or a host you manage over SSH:

```python
from swiftarena import DockerSandbox

local = DockerSandbox()
remote = DockerSandbox("ssh://builder@gpu-host")
```

Containers run with `--network none`, a read-only root, all capabilities
dropped, `no-new-privileges`, a non-root user, a process limit, and no
published ports. A container shares the host's kernel, so run untrusted
jobs on a host that holds nothing else you care about.

- **Host.** `docker_host` defaults to `$DOCKER_HOST`, then to
  `unix:///var/run/docker.sock`. Every call passes `--host`, so the current
  Docker context is ignored. If your daemon listens on another socket, as
  Colima's does, export it:

    ```bash
    export DOCKER_HOST="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
    ```

- **No TCP.** A `tcp://` address raises `ValueError` when you construct the
  sandbox. The Docker API is never reached over an open TCP port.
- **SSH.** The CLI opens an SSH connection for each call. Share one
  connection by adding these lines to the host's entry in `~/.ssh/config`:

    ```text
    Host gpu-host
        ControlMaster auto
        ControlPath ~/.ssh/control-%C
        ControlPersist 10m
    ```

- **Image.** The image needs `sleep`, which keeps the container alive, and
  `tar` when the job has files.
- **Leftovers.** Every container carries the label `swiftarena.sandbox`. If
  a teardown fails, list what it left with
  `docker ps --filter label=swiftarena.sandbox`.

## Next steps

- [Judges and rewards](judges.md): score what an agent wrote.
- [Writing a connector](../connectors.md#sandbox): add a sandbox for another
  provider.
- [Sandboxes](../design.md#sandboxes) in the design: the interface, the
  isolation table, and the contract every sandbox passes.
- [API reference](../reference/sandboxes.md): `Sandbox`, `Session`, `Job`,
  `Limits`, `JobResult`, and `OutputCapture`.
