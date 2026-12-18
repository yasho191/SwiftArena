"""A task's Kubernetes manifests, and the facts each pod's manifests give it, read back.

An engine stage is one JobSet: the experiment pod, which serves the candidate's image, on a
GPU node, and the evaluator on the CPU pool, in the experiment pod's zone. Every other task is
one Job. Each pod gets a Secret that holds only its own part of the task, and a NetworkPolicy
that names everything it may reach.
`pod_facts` reads those manifests back, so the pod-class rules check what was rendered.
"""

import json
from collections.abc import Mapping
from typing import Any

from swiftarena.errors import ManifestError
from swiftarena.executors.base import CONTROL_PORT, ENGINE_PORT, PodFacts
from swiftarena.executors.records import (
    GROUPS,
    PODS,
    Container,
    KubernetesConfig,
    PodName,
    TaskSpec,
)

TASK_LABEL = "swiftarena.dev/task"
ROLE_LABEL = "swiftarena.dev/role"
ATTEMPT_LABEL = "swiftarena.dev/attempt"
POOL_LABEL = "swiftarena.dev/pool"
BENCH_TAINT = "swiftarena.dev/bench"
BENCH_SLOT = "swiftarena.dev/bench-slot"
QUEUE_LABEL = "kueue.x-k8s.io/queue-name"
GPU = "nvidia.com/gpu"
API_AUDIENCE = "swiftarena-api"
USER = 65534
ENGINE_STAGES = frozenset({"integration", "e2e", "confirm", "aa"})
_DNS = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
}
_DNS_PORTS = [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]


def render(task: TaskSpec, config: KubernetesConfig) -> dict[str, str]:
    """The attempt's manifests, as YAML documents by file name."""
    import yaml

    docs: dict[str, Any] = {}
    if task.kind in ENGINE_STAGES:
        docs["jobset.yaml"] = _jobset(task, config)
    else:
        ((pod, container),) = task.pods.items()
        docs["job.yaml"] = _job(task, config, pod, container)
    for pod in task.pods:
        docs[f"secret-{pod}.yaml"] = _secret(task, config, pod)
        docs[f"policy-{pod}.yaml"] = _policy(task, config, pod)
    return {name: yaml.safe_dump(doc, sort_keys=False) for name, doc in docs.items()}


def pod_facts(manifests: Mapping[str, str], config: KubernetesConfig) -> dict[str, PodFacts]:
    """Each pod's facts, read from the workload's pod templates and every NetworkPolicy that
    selects it, as Kubernetes combines them.

    The reading is closed: a document of another kind or namespace, a second workload or a
    second template for one pod, and any pod field, container field, volume, or policy shape
    it doesn't understand raise `ManifestError`, rather than pass unread.
    """
    import yaml

    docs = [yaml.safe_load(text) for text in manifests.values()]
    for doc in docs:
        if doc.get("kind") not in _KINDS:
            raise ManifestError(f"a {doc.get('kind')!r} is not a manifest a task may hold")
        if doc.get("metadata", {}).get("namespace") != config.namespace:
            raise ManifestError(
                f"{doc['kind']} {doc['metadata'].get('name')!r} is outside {config.namespace}"
            )
    workloads = [doc for doc in docs if doc["kind"] in {"JobSet", "Job"}]
    if len(workloads) != 1:
        raise ManifestError(f"a task holds one JobSet or Job, not {len(workloads)}")
    (workload,) = workloads
    templates: dict[str, dict[str, Any]] = {}
    for template in _templates(workload):
        role = template["metadata"]["labels"][ROLE_LABEL]
        if role in templates:
            raise ManifestError(f"{role}: the workload holds two templates for it")
        templates[role] = template
    policies = [doc for doc in docs if doc["kind"] == "NetworkPolicy"]
    name = workload["metadata"]["name"]
    return {
        role: _facts(role, name, template, policies, config) for role, template in templates.items()
    }


_KINDS = frozenset({"JobSet", "Job", "Secret", "NetworkPolicy"})
_POD_FIELDS = frozenset(
    {
        "restartPolicy",
        "automountServiceAccountToken",
        "enableServiceLinks",
        "serviceAccountName",
        "securityContext",
        "nodeSelector",
        "containers",
        "volumes",
        "tolerations",
        "affinity",
    }
)
_CONTAINER_FIELDS = frozenset(
    {"name", "image", "args", "env", "resources", "securityContext", "volumeMounts"}
)
# Only candidate pods run code that isn't the platform's; DNS can carry data out, so they get none.
_CANDIDATES = frozenset(
    pod for pods in PODS.values() for pod, pod_class in pods.items() if pod_class == "candidate"
)


def _templates(doc: dict[str, Any]) -> list[dict[str, Any]]:
    if doc["kind"] == "JobSet":
        jobs = doc["spec"]["replicatedJobs"]
        if any(job.get("replicas", 1) != 1 for job in jobs):
            raise ManifestError("every replicated job runs one pod")
        return [job["template"]["spec"]["template"] for job in jobs]
    return [doc["spec"]["template"]]


def _labels(task: TaskSpec, pod: str) -> dict[str, str]:
    return {TASK_LABEL: task.key.task[:12], ATTEMPT_LABEL: str(task.attempt), ROLE_LABEL: pod}


def _pool(task: TaskSpec, config: KubernetesConfig, pod: PodName) -> str:
    group = GROUPS[pod]
    if group == "evaluator":
        return config.cpu_pool
    if group == "researcher" or task.kind == "integration":
        return config.dev_pool
    return config.bench_pool


def _pod_template(
    task: TaskSpec, config: KubernetesConfig, pod: PodName, container: Container
) -> dict[str, Any]:
    pod_class = PODS[task.kind][pod]
    pool = _pool(task, config, pod)
    bench = pool == config.bench_pool
    resources: dict[str, Any] = {"cpu": f"{container.cpus:g}", "memory": f"{container.memory_mb}Mi"}
    if container.devices:
        resources[GPU] = container.devices
    if bench and GROUPS[pod] == "experiment":
        resources[BENCH_SLOT] = 1
    mounts: list[dict[str, Any]] = [
        {"name": "task", "mountPath": "/task", "readOnly": True},
        {"name": "tmp", "mountPath": "/tmp"},
        {"name": "shm", "mountPath": "/dev/shm"},
    ]
    volumes: list[dict[str, Any]] = [
        {"name": "task", "secret": {"secretName": f"{task.name}-{pod}"}},
        {"name": "tmp", "emptyDir": {"sizeLimit": "4Gi"}},
        {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": f"{container.shm_mb}Mi"}},
    ]
    if container.data:
        mounts += [
            {"name": "data", "mountPath": path, "subPath": sub, "readOnly": True}
            for path, sub in sorted(container.data.items())
        ]
        volumes.append(
            {
                "name": "data",
                "persistentVolumeClaim": {"claimName": config.data_claim, "readOnly": True},
            }
        )
    if pod_class == "researcher":
        mounts.append(
            {"name": "api-token", "mountPath": "/var/run/secrets/swiftarena", "readOnly": True}
        )
        volumes.append(
            {
                "name": "api-token",
                "projected": {
                    "sources": [
                        {
                            "serviceAccountToken": {
                                "audience": API_AUDIENCE,
                                "expirationSeconds": 3600,
                                "path": "token",
                            }
                        }
                    ]
                },
            }
        )
    spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "serviceAccountName": (
            config.staging_service_account if pod == "staging" else config.task_service_account
        ),
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": USER,
            "runAsGroup": USER,
            "fsGroup": USER,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "nodeSelector": {POOL_LABEL: pool},
        "containers": [
            {
                "name": pod,
                "image": container.image,
                "args": list(container.command),
                "env": [
                    {"name": key, "value": value} for key, value in sorted(container.env.items())
                ],
                "resources": {"requests": resources, "limits": dict(resources)},
                "securityContext": {
                    "privileged": False,
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": pod_class != "researcher",
                    "capabilities": {"drop": ["ALL"]},
                },
                "volumeMounts": mounts,
            }
        ],
        "volumes": volumes,
    }
    if bench:
        spec["tolerations"] = [{"key": BENCH_TAINT, "value": "true", "effect": "NoSchedule"}]
    if pod == "evaluator":
        experiment = {**_labels(task, "experiment")}
        spec["affinity"] = {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {"matchLabels": experiment},
                        "topologyKey": "topology.kubernetes.io/zone",
                    }
                ]
            }
        }
    metadata: dict[str, Any] = {"labels": _labels(task, pod)}
    if GROUPS[pod] == "experiment":
        metadata["annotations"] = {"karpenter.sh/do-not-disrupt": "true"}
    return {"metadata": metadata, "spec": spec}


def _workload_metadata(task: TaskSpec, config: KubernetesConfig) -> dict[str, Any]:
    return {
        "name": task.name,
        "namespace": config.namespace,
        "labels": {
            TASK_LABEL: task.key.task[:12],
            ATTEMPT_LABEL: str(task.attempt),
            QUEUE_LABEL: config.queue,
        },
    }


def _jobset(task: TaskSpec, config: KubernetesConfig) -> dict[str, Any]:
    return {
        "apiVersion": "jobset.x-k8s.io/v1alpha2",
        "kind": "JobSet",
        "metadata": _workload_metadata(task, config),
        "spec": {
            "suspend": True,
            # One deadline for the stage, honored where JobSet's JobSetActiveDeadlineSeconds
            # feature gate is on; each job's own deadline below bounds it either way.
            "activeDeadlineSeconds": task.deadline_s,
            "successPolicy": {"operator": "All", "targetReplicatedJobs": ["evaluator"]},
            "failurePolicy": {"maxRestarts": 0},
            "replicatedJobs": [
                {
                    "name": pod,
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "backoffLimit": 0,
                            "activeDeadlineSeconds": task.deadline_s,
                            "template": _pod_template(task, config, pod, task.pods[pod]),
                        }
                    },
                }
                for pod in ("experiment", "evaluator")
            ],
        },
    }


def _job(
    task: TaskSpec, config: KubernetesConfig, pod: PodName, container: Container
) -> dict[str, Any]:
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": _workload_metadata(task, config),
        "spec": {
            "suspend": True,
            "backoffLimit": 0,
            "activeDeadlineSeconds": task.deadline_s,
            "ttlSecondsAfterFinished": 86400,
            "template": _pod_template(task, config, pod, container),
        },
    }


def _secret(task: TaskSpec, config: KubernetesConfig, pod: PodName) -> dict[str, Any]:
    own = task.model_copy(update={"secret": {pod: task.secret[pod]} if pod in task.secret else {}})
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"{task.name}-{pod}",
            "namespace": config.namespace,
            "labels": _labels(task, pod),
        },
        "type": "Opaque",
        "stringData": {"task.json": json.dumps(own.model_dump(mode="json"), sort_keys=True)},
    }


def _same_task(task: TaskSpec, pod: str) -> dict[str, Any]:
    return {"podSelector": {"matchLabels": _labels(task, pod)}}


def _control(config: KubernetesConfig, labels: Mapping[str, str]) -> dict[str, Any]:
    return {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": config.control_namespace}
        },
        "podSelector": {"matchLabels": dict(labels)},
    }


def _cidrs(cidrs: list[str], port: int) -> dict[str, Any]:
    return {
        "to": [{"ipBlock": {"cidr": cidr}} for cidr in cidrs],
        "ports": [{"protocol": "TCP", "port": port}],
    }


def _policy(task: TaskSpec, config: KubernetesConfig, pod: PodName) -> dict[str, Any]:
    engine_ports = [
        {"protocol": "TCP", "port": ENGINE_PORT},
        {"protocol": "TCP", "port": CONTROL_PORT},
    ]
    dns = {"to": [_DNS], "ports": _DNS_PORTS}
    ingress: list[dict[str, Any]] = []
    egress: list[dict[str, Any]] = []
    if pod == "experiment":
        ingress = [{"from": [_same_task(task, "evaluator")], "ports": engine_ports}]
    elif pod == "evaluator":
        egress = [
            {"to": [_same_task(task, "experiment")], "ports": engine_ports},
            dns,
            _cidrs(config.s3_cidrs, 443),
        ]
    elif pod == "researcher":
        egress = [
            dns,
            {
                "to": [_control(config, config.api_labels)],
                "ports": [{"protocol": "TCP", "port": config.api_port}],
            },
            {
                "to": [_control(config, config.gateway_labels)],
                "ports": [{"protocol": "TCP", "port": config.gateway_port}],
            },
        ]
    elif pod in {"static", "baseline"}:
        egress = [dns, _cidrs(config.s3_cidrs, 443)]
    elif pod == "staging":
        egress = [dns, _cidrs(config.s3_cidrs, 443)]
        if config.staging_cidrs:
            egress.append(_cidrs(config.staging_cidrs, 443))
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": f"{task.name}-{pod}",
            "namespace": config.namespace,
            "labels": _labels(task, pod),
        },
        "spec": {
            "podSelector": {"matchLabels": _labels(task, pod)},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": ingress,
            "egress": egress,
        },
    }


def _facts(
    role: str,
    name: str,
    template: dict[str, Any],
    policies: list[dict[str, Any]],
    config: KubernetesConfig,
) -> PodFacts:
    spec = template["spec"]
    unknown = sorted(set(spec) - _POD_FIELDS)
    if unknown:
        raise ManifestError(f"{role}: the pod sets {', '.join(unknown)}, which a task may not")
    if len(spec.get("containers", [])) != 1:
        raise ManifestError(f"{role}: a task's pod has one container")
    (container,) = spec["containers"]
    unknown = sorted(set(container) - _CONTAINER_FIELDS)
    if unknown:
        raise ManifestError(f"{role}: the container sets {', '.join(unknown)}, which it may not")
    volumes = {volume["name"]: volume for volume in spec.get("volumes", [])}
    for volume in volumes.values():
        _check_volume(role, name, volume, config)
    for mount in container.get("volumeMounts", []):
        volume = volumes.get(mount["name"])
        if volume is None:
            raise ManifestError(f"{role}: it mounts {mount['name']!r}, which isn't a volume")
        if ("persistentVolumeClaim" in volume or "secret" in volume) and not mount.get("readOnly"):
            raise ManifestError(f"{role}: it mounts {mount['name']!r} writable")
    security = {**spec.get("securityContext", {}), **container.get("securityContext", {})}
    capabilities = security.get("capabilities", {})
    user, group = security.get("runAsUser"), security.get("runAsGroup")
    tokens = [
        source["serviceAccountToken"]
        for volume in volumes.values()
        for source in volume.get("projected", {}).get("sources", [])
    ]
    labels = template["metadata"]["labels"]
    peers, network, egress, api = _reach(role, labels, policies, config)
    limits = container.get("resources", {}).get("limits", {})
    return PodFacts(
        image=container["image"],
        user=None if user is None else f"{user}:{group if group is not None else user}",
        privileged=bool(security.get("privileged", False)),
        capabilities_dropped="ALL" in capabilities.get("drop", []) and not capabilities.get("add"),
        no_new_privileges=security.get("allowPrivilegeEscalation") is False,
        seccomp=str(security.get("seccompProfile", {}).get("type", "Unconfined")),
        read_only_root=bool(security.get("readOnlyRootFilesystem", False)),
        network=network,
        egress=egress,
        peers=frozenset(peers),
        api=api,
        kubernetes_token=spec.get("automountServiceAccountToken") is not False
        or any(token.get("audience") != API_AUDIENCE for token in tokens),
        aws_role=spec.get("serviceAccountName") == config.staging_service_account,
        devices=int(limits.get(GPU, 0)),
    )


def _check_volume(role: str, name: str, volume: dict[str, Any], config: KubernetesConfig) -> None:
    """Allow only the pod's own Secret, scratch space, the read-only data claim, and the API's
    projected token; anything else could reach another pod's secret, a token, or the host."""
    kinds = set(volume) - {"name"}
    if kinds == {"emptyDir"}:
        return
    if kinds == {"secret"} and volume["secret"].get("secretName") == f"{name}-{role}":
        return
    claim = volume.get("persistentVolumeClaim", {})
    if (
        kinds == {"persistentVolumeClaim"}
        and claim.get("claimName") == config.data_claim
        and claim.get("readOnly")
    ):
        return
    sources = volume.get("projected", {}).get("sources", [])
    if (
        kinds == {"projected"}
        and sources
        and all(set(src) == {"serviceAccountToken"} for src in sources)
    ):
        return
    raise ManifestError(f"{role}: the volume {volume['name']!r} isn't one a task's pod may mount")


def _selects(policy: dict[str, Any], labels: Mapping[str, str]) -> bool:
    selector = policy["spec"].get("podSelector", {})
    if set(selector) - {"matchLabels"}:
        raise ManifestError(f"policy {policy['metadata']['name']!r} selects pods by expressions")
    return all(labels.get(key) == value for key, value in selector.get("matchLabels", {}).items())


def _reach(
    role: str,
    labels: Mapping[str, str],
    policies: list[dict[str, Any]],
    config: KubernetesConfig,
) -> tuple[set[str], bool, bool, bool]:
    """The task's pods the pod may reach; whether it has a network; whether anything outside
    its task may reach it or it may reach anything beyond the sanctioned endpoints; and whether
    it reaches the API, the gateway, or S3. Every policy that selects the pod applies, and a pod
    no policy isolates in a direction is open in that direction."""
    selecting = [policy for policy in policies if _selects(policy, labels)]
    types = {kind for policy in selecting for kind in policy["spec"].get("policyTypes", [])}
    if types != {"Ingress", "Egress"}:
        return set(), True, True, True
    task = labels[TASK_LABEL]
    peers: set[str] = set()
    network = egress = api = False
    endpoints = {
        json.dumps(_control(config, labels_), sort_keys=True): port
        for labels_, port in (
            (config.api_labels, config.api_port),
            (config.gateway_labels, config.gateway_port),
        )
    }
    dns = json.dumps(_DNS, sort_keys=True)
    for policy in selecting:
        for direction, key in (("ingress", "from"), ("egress", "to")):
            for rule in policy["spec"].get(direction, []):
                network = True
                ports = rule.get("ports")
                for peer in rule.get(key) or [{}]:
                    encoded = json.dumps(peer, sort_keys=True)
                    peer_labels = peer.get("podSelector", {}).get("matchLabels", {})
                    if set(peer) == {"podSelector"} and peer_labels.get(TASK_LABEL) == task:
                        peers.add(peer_labels.get(ROLE_LABEL, "*"))
                    elif direction == "ingress":
                        # Anything outside its own task that may connect in counts as egress too.
                        egress = True
                    elif (encoded in endpoints and _only(ports, "TCP", endpoints[encoded])) or (
                        set(peer) == {"ipBlock"} and _s3(peer["ipBlock"], ports, config)
                    ):
                        api = True
                    elif encoded == dns and role not in _CANDIDATES and _dns_only(ports):
                        pass
                    else:
                        egress = True
    return peers, network, egress, api


def _only(ports: list[dict[str, Any]] | None, protocol: str, port: int) -> bool:
    return bool(ports) and all(
        p.get("protocol", "TCP") == protocol and p.get("port") == port and "endPort" not in p
        for p in ports or []
    )


def _dns_only(ports: list[dict[str, Any]] | None) -> bool:
    return bool(ports) and all(
        p.get("protocol", "TCP") in {"UDP", "TCP"} and p.get("port") == 53 and "endPort" not in p
        for p in ports or []
    )


def _s3(
    block: dict[str, Any], ports: list[dict[str, Any]] | None, config: KubernetesConfig
) -> bool:
    return (
        block.get("cidr") in config.s3_cidrs
        and not block.get("except")
        and _only(ports, "TCP", 443)
    )
