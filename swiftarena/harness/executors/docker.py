import asyncio
import contextlib
import json
import os
import shutil
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.errors import TaskError, TransientTaskError
from swiftarena.harness.api.sockets import socket_directory
from swiftarena.harness.executors.base import (
    API_SOCKET,
    ENGINE_PORT,
    PODS,
    TASK_FILE,
    Executor,
    Observation,
    Phase,
    PodFacts,
    TaskSpec,
)

LOCAL_SOCKET = "unix:///var/run/docker.sock"
USER = "65534:65534"
PIDS_LIMIT = 4096
DEVICES = "{DEVICES}"
_ENGINE_STAGES = {"integration", "e2e", "confirm", "aa"}
# An internal network still gives the host an address on its bridge, through which a container
# reaches the host's own services; without that address, the containers reach only each other.
_NO_HOST_ADDRESS = {"com.docker.network.bridge.inhibit_ipv4": "true"}
_UNSUPPORTED = {"session": "H.8", "stage-data": "H.9"}
_TRANSIENT = (
    "cannot connect to the docker daemon",
    "connection refused",
    "connection reset",
    "context deadline exceeded",
    "i/o timeout",
    "toomanyrequests",
)
_GONE = ("no such container", "no such object", "no such network", "not found")


class DockerExecutor(Executor):
    """Runs a task's pods as containers on one Docker host, handing out GPUs from `devices`.

    An engine stage's engine and evaluator share an internal network of their own, which
    reaches nothing else. A kernel or other one-pod task gets no network. Trusted containers
    reach the task API through a Unix socket mounted for them alone, which the launching
    process serves with `TaskServer`; candidate containers read `/task/task.json` instead.
    A task that needs more GPUs than are free raises `TransientTaskError`, so the caller
    retries it later, which keeps tasks in order without a queue of the executor's own.
    """

    def __init__(
        self,
        run_dir: str | Path,
        *,
        data_dir: str | Path | None = None,
        devices: Sequence[str] = ("0",),
        docker_host: str | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.data_dir = None if data_dir is None else Path(data_dir)
        self.devices = list(devices)
        self.docker_host = docker_host
        self._host = _checked_host(docker_host)
        # Choosing free devices and creating the containers that hold them is one step.
        self._launching = asyncio.Lock()

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            runtime={
                "run_dir": str(self.run_dir),
                "data_dir": None if self.data_dir is None else str(self.data_dir),
                "devices": self.devices,
                "docker_host": self.docker_host,
            },
        )

    def _render(self, task: TaskSpec) -> Mapping[str, str]:
        if task.kind in _UNSUPPORTED:
            raise TaskError(f"DockerExecutor runs {task.kind} tasks from {_UNSUPPORTED[task.kind]}")
        manifests: dict[str, Any] = {}
        if task.kind in _ENGINE_STAGES:
            manifests["network.json"] = {
                "name": task.name,
                "internal": True,
                "options": _NO_HOST_ADDRESS,
                "labels": _labels(task),
            }
        for pod, pod_class in PODS[task.kind].items():
            container = task.pods[pod]
            options = [
                *("--name", f"{task.name}-{pod}", "--hostname", pod, "--user", USER),
                *(f"--label={key}={value}" for key, value in _labels(task, pod).items()),
                *("--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
                *("--pids-limit", str(PIDS_LIMIT), "--cpus", f"{container.cpus:g}"),
                *(
                    "--memory",
                    f"{container.memory_mb}m",
                    "--memory-swap",
                    f"{container.memory_mb}m",
                ),
                *("--shm-size", f"{container.shm_mb}m"),
                *("--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={container.memory_mb}m,mode=1777"),
                *("--env", "HOME=/tmp"),
                *(f"--env={key}={value}" for key, value in sorted(container.env.items())),
            ]
            if task.kind in _ENGINE_STAGES:
                options += ["--network", task.name, "--network-alias", pod]
            else:
                options += ["--network", "none"]
            if pod == "evaluator":
                options.append(f"--env=SWIFTARENA_ENGINE_URL=http://engine:{ENGINE_PORT}")
            if container.devices:
                options += ["--gpus", f'"device={DEVICES}"']
            task_dir = self.run_dir / task.name
            if pod_class == "candidate":
                options.append(_bind(task_dir / "task.json", TASK_FILE))
            else:
                api = socket_directory(self.run_dir, task, pod)
                options.append(_bind(api, str(PurePosixPath(API_SOCKET).parent), read_only=False))
            for target, subpath in sorted(container.data.items()):
                options.append(_bind(self._data(subpath), target))
            manifests[f"{pod}.json"] = {
                "name": f"{task.name}-{pod}",
                "devices": container.devices,
                "options": options,
                "image": container.image,
                "command": container.command,
            }
        return {path: json.dumps(body, indent=2) + "\n" for path, body in manifests.items()}

    def _pods(self, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]:
        network = json.loads(manifests.get("network.json", "{}"))
        isolated = network.get("internal") and network.get("options", {}) == _NO_HOST_ADDRESS
        internal = {network["name"]} if isolated else set()
        pods = {
            path.removesuffix(".json"): json.loads(body)
            for path, body in manifests.items()
            if path != "network.json"
        }
        networks = {pod: _option(body["options"], "--network") for pod, body in pods.items()}
        facts = {}
        for pod, body in pods.items():
            options = body["options"]
            mounts = [_mount(value) for value in _values(options, "--mount")]
            env = [value.partition("=")[0] for value in _values(options, "--env")]
            mine = networks[pod]
            facts[pod] = PodFacts(
                image=body["image"],
                user=_option(options, "--user"),
                privileged="--privileged" in options,
                capabilities_dropped=_option(options, "--cap-drop") == "ALL"
                and "--cap-add" not in options,
                no_new_privileges="no-new-privileges" in _values(options, "--security-opt"),
                seccomp="unconfined"
                if "seccomp=unconfined" in _values(options, "--security-opt")
                else "RuntimeDefault",
                read_only_root="--read-only" in options,
                network=mine != "none",
                egress=mine not in internal | {"none"},
                peers=frozenset(
                    other
                    for other, net in networks.items()
                    if other != pod and net == mine != "none"
                ),
                api=any(mount["dst"] == str(PurePosixPath(API_SOCKET).parent) for mount in mounts),
                kubernetes_token=False,
                aws_role=any(name.startswith("AWS_") for name in env)
                or any(".aws" in mount["src"] for mount in mounts),
                devices=body["devices"] if "--gpus" in options else 0,
            )
        return facts

    async def _create(self, task: TaskSpec, manifests: Mapping[str, str]) -> None:
        async with self._launching:
            await self._create_unlocked(task, manifests)

    async def _create_unlocked(self, task: TaskSpec, manifests: Mapping[str, str]) -> None:
        existing = await self._containers(task.name)
        pods = {
            path: json.loads(body) for path, body in manifests.items() if path != "network.json"
        }
        needed = sum(body["devices"] for body in pods.values() if body["name"] not in existing)
        devices = await self._free_devices(needed) if needed else []
        self._write_task_files(task)
        if "network.json" in manifests and not await self._exists("network", task.name):
            network = json.loads(manifests["network.json"])
            labels = [f"--label={key}={value}" for key, value in network["labels"].items()]
            options = [f"--opt={key}={value}" for key, value in network["options"].items()]
            await self._check("network", "create", "--internal", *options, *labels, network["name"])
        for body in pods.values():
            if body["name"] in existing:
                continue
            options = list(body["options"])
            if body["devices"]:
                assigned, devices = devices[: body["devices"]], devices[body["devices"] :]
                value = ",".join(assigned)
                options = [option.replace(DEVICES, value) for option in options]
                options.append(f"--label=swiftarena.devices={value}")
            await self._check("container", "create", *options, body["image"], *body["command"])
        for name in sorted(pods, key=lambda path: path != "engine.json"):
            container = pods[name]["name"]
            if await self._state(container) == "created":
                await self._check("container", "start", container)

    async def _status(self, name: str) -> Observation:
        containers = await self._inspect(name)
        if not containers:
            return Observation(phase="absent")
        by_pod = {item["Config"]["Labels"]["swiftarena.pod"]: item for item in containers}
        primary = by_pod.get("evaluator") or next(iter(by_pod.values()))
        states = {pod: item["State"] for pod, item in by_pod.items()}
        phase: Phase
        if primary["State"]["Status"] in {"exited", "dead"}:
            phase = "succeeded" if primary["State"]["ExitCode"] == 0 else "failed"
        elif any(state["Status"] == "running" for state in states.values()):
            phase = "running"
        else:
            phase = "pending"
        reason = next(
            (
                "OOMKilled" if state.get("OOMKilled") else state.get("Error")
                for state in states.values()
                if state.get("OOMKilled") or state.get("Error")
            ),
            None,
        )
        return Observation(
            phase=phase,
            exit_codes={
                f"{pod}/{pod}": state["ExitCode"] if state["Status"] in {"exited", "dead"} else None
                for pod, state in states.items()
            },
            reason=reason,
            started_at=_time(primary["State"].get("StartedAt")),
            finished_at=_time(primary["State"].get("FinishedAt")),
        )

    async def _read_log(self, name: str, container: str, follow: bool) -> AsyncIterator[bytes]:
        flags = ["--follow"] if follow else []
        process = await self._start("container", "logs", *flags, f"{name}-{container}", stderr=PIPE)
        assert process.stdout and process.stderr
        try:
            while chunk := await process.stdout.read(1 << 16):
                yield chunk
            stderr = await process.stderr.read()
            if await process.wait():
                raise _error(f"reading the log of {name}-{container}", stderr)
        finally:
            await _stop(process)

    async def _delete(self, name: str) -> None:
        containers = await self._containers(name)
        if containers:
            await self._check("container", "rm", "--force", *sorted(containers), gone_is_fine=True)
        if await self._exists("network", name):
            await self._check("network", "rm", name, gone_is_fine=True)
        await asyncio.to_thread(shutil.rmtree, self.run_dir / name, True)

    def _data(self, subpath: str) -> Path:
        if self.data_dir is None:
            raise TaskError("a container mounts data, and this executor has no data_dir")
        parts = PurePosixPath(subpath).parts
        if not parts or subpath.startswith("/") or any(part in {".", ".."} for part in parts):
            raise TaskError(f"{subpath!r} is not a path inside the data volume")
        return self.data_dir.joinpath(*parts)

    def _write_task_files(self, task: TaskSpec) -> None:
        task_dir = self.run_dir / task.name
        task_dir.mkdir(parents=True, exist_ok=True)
        for pod, pod_class in PODS[task.kind].items():
            if pod_class != "candidate":
                directory = socket_directory(self.run_dir, task, pod)
                directory.mkdir(exist_ok=True)
                directory.chmod(0o755)
        task_file = task_dir / "task.json"
        if not task_file.exists():
            task_file.write_text(task.model_dump_json(), encoding="utf-8")
            task_file.chmod(0o444)

    async def _free_devices(self, needed: int) -> list[str]:
        used: set[str] = set()
        for item in await self._inspect(None):
            if item["State"]["Status"] in {"created", "running", "restarting", "paused"}:
                held = item["Config"]["Labels"].get("swiftarena.devices", "")
                used.update(filter(None, held.split(",")))
        free = [device for device in self.devices if device not in used]
        if len(free) < needed:
            raise TransientTaskError(
                f"the task needs {needed} devices and {len(free)} of {len(self.devices)} are free"
            )
        return free[:needed]

    async def _containers(self, name: str) -> set[str]:
        return {item["Name"].lstrip("/") for item in await self._inspect(name)}

    async def _inspect(self, name: str | None) -> list[dict[str, Any]]:
        filters = ["--filter", "label=swiftarena.task"]
        if name is not None:
            filters += ["--filter", f"label=swiftarena.attempt={name}"]
        listed = await self._check("container", "ls", "--all", "--quiet", *filters)
        ids = listed.decode().split()
        if not ids:
            return []
        code, stdout, stderr = await self._docker("container", "inspect", *ids)
        if code and not _says(stderr, _GONE):
            raise _error("inspecting containers", stderr)
        found: list[dict[str, Any]] = json.loads(stdout or b"[]")
        return found

    async def _state(self, container: str) -> str | None:
        code, stdout, stderr = await self._docker(
            "container", "inspect", "--format", "{{.State.Status}}", container
        )
        if code:
            if _says(stderr, _GONE):
                return None
            raise _error(f"inspecting {container}", stderr)
        return stdout.decode().strip()

    async def _exists(self, kind: str, name: str) -> bool:
        code, _, stderr = await self._docker(kind, "inspect", name)
        if code and not _says(stderr, _GONE):
            raise _error(f"inspecting {kind} {name}", stderr)
        return code == 0

    async def _check(self, *args: str, gone_is_fine: bool = False) -> bytes:
        code, stdout, stderr = await self._docker(*args)
        if code and not (gone_is_fine and _says(stderr, _GONE)):
            raise _error(" ".join(args[:2]), stderr)
        return stdout

    async def _docker(self, *args: str) -> tuple[int, bytes, bytes]:
        process = await self._start(*args, stderr=PIPE)
        try:
            stdout, stderr = await process.communicate()
        finally:
            await _stop(process)
        assert process.returncode is not None
        return process.returncode, stdout, stderr

    async def _start(self, *args: str, stderr: int) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(
                "docker", "--host", self._host, *args, stdin=DEVNULL, stdout=PIPE, stderr=stderr
            )
        except FileNotFoundError as error:
            raise TaskError("the docker CLI is not on PATH") from error


def _labels(task: TaskSpec, pod: str | None = None) -> dict[str, str]:
    labels = {"swiftarena.task": task.key.task, "swiftarena.attempt": task.name}
    if pod is not None:
        labels["swiftarena.pod"] = pod
    return labels


def _bind(source: Path, target: str, *, read_only: bool = True) -> str:
    if "," in str(source) or "," in target:
        raise TaskError(f"a bind mount path holds a comma: {source} or {target}")
    return f"--mount=type=bind,src={source},dst={target}" + (",readonly" if read_only else "")


def _option(options: Sequence[str], flag: str) -> str | None:
    values = _values(options, flag)
    return values[-1] if values else None


def _values(options: Sequence[str], flag: str) -> list[str]:
    values = []
    for index, option in enumerate(options):
        if option == flag and index + 1 < len(options):
            values.append(options[index + 1])
        elif option.startswith(flag + "="):
            values.append(option.partition("=")[2])
    return values


def _mount(value: str) -> dict[str, str]:
    fields = dict(part.partition("=")[::2] for part in value.split(","))
    return {"src": fields.get("src", ""), "dst": fields.get("dst", "")}


def _time(value: str | None) -> datetime | None:
    if not value or value.startswith("0001-01-01"):
        return None
    head, _, fraction = value.rstrip("Z").partition(".")
    return datetime.fromisoformat(f"{head}.{(fraction or '0')[:6]:0<6}+00:00")


def _checked_host(docker_host: str | None) -> str:
    host = docker_host if docker_host is not None else os.environ.get("DOCKER_HOST", LOCAL_SOCKET)
    url = urlsplit(host)
    if (url.scheme == "unix" and url.path) or (url.scheme == "ssh" and url.hostname):
        return host
    source = "docker_host" if docker_host is not None else "DOCKER_HOST"
    raise ValueError(
        f"{source} is {host!r}; DockerExecutor reaches Docker only through a unix:// socket "
        "or an ssh:// host, never an open TCP port"
    )


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


def _error(doing: str, stderr: bytes) -> TaskError:
    text = stderr.decode(errors="replace").strip()
    transient = _says(stderr, _TRANSIENT)
    return (TransientTaskError if transient else TaskError)(f"docker {doing}: {text}")


def _says(stderr: bytes, markers: tuple[str, ...]) -> bool:
    text = stderr.decode(errors="replace").lower()
    return any(marker in text for marker in markers)
