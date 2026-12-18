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
    """Each pod's facts, read from the workload's pod templates and the pod's NetworkPolicy."""
    import yaml

    docs = [yaml.safe_load(text) for text in manifests.values()]
    templates = {
        template["metadata"]["labels"][ROLE_LABEL]: template
        for doc in docs
        for template in _templates(doc)
    }
    policies = {
        doc["spec"]["podSelector"]["matchLabels"][ROLE_LABEL]: doc
        for doc in docs
        if doc.get("kind") == "NetworkPolicy"
    }
    return {
        role: _facts(template, policies.get(role), config) for role, template in templates.items()
    }


def _templates(doc: dict[str, Any]) -> list[dict[str, Any]]:
    if doc.get("kind") == "JobSet":
        return [job["template"]["spec"]["template"] for job in doc["spec"]["replicatedJobs"]]
    if doc.get("kind") == "Job":
        return [doc["spec"]["template"]]
    return []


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
    template: dict[str, Any], policy: dict[str, Any] | None, config: KubernetesConfig
) -> PodFacts:
    spec = template["spec"]
    (container,) = spec["containers"]
    pod_security = spec.get("securityContext", {})
    security = {**pod_security, **container.get("securityContext", {})}
    user, group = security.get("runAsUser"), security.get("runAsGroup")
    projected = [
        source["serviceAccountToken"]
        for volume in spec.get("volumes", [])
        for source in volume.get("projected", {}).get("sources", [])
        if "serviceAccountToken" in source
    ]
    task = template["metadata"]["labels"][TASK_LABEL]
    peers, network, egress, api = _reach(policy, task, config)
    limits = container.get("resources", {}).get("limits", {})
    return PodFacts(
        image=container["image"],
        user=None if user is None else f"{user}:{group if group is not None else user}",
        privileged=bool(security.get("privileged", False)),
        capabilities_dropped="ALL" in security.get("capabilities", {}).get("drop", []),
        no_new_privileges=security.get("allowPrivilegeEscalation") is False,
        seccomp=str(security.get("seccompProfile", {}).get("type", "Unconfined")),
        read_only_root=bool(security.get("readOnlyRootFilesystem", False)),
        network=network,
        egress=egress,
        peers=frozenset(peers),
        api=api,
        kubernetes_token=spec.get("automountServiceAccountToken") is not False
        or any(token.get("audience") != API_AUDIENCE for token in projected),
        aws_role=spec.get("serviceAccountName") == config.staging_service_account,
        devices=int(limits.get(GPU, 0)),
    )


def _reach(
    policy: dict[str, Any] | None, task: str, config: KubernetesConfig
) -> tuple[set[str], bool, bool, bool]:
    """The task's pods a policy lets its pod reach, and whether it has a network, egress beyond
    the sanctioned endpoints, and a path to the API, the gateway, or S3."""
    if policy is None or "Egress" not in policy["spec"].get("policyTypes", []):
        return set(), True, True, True
    spec = policy["spec"]
    peers: set[str] = set()
    network = bool(spec.get("ingress")) or bool(spec.get("egress"))
    egress = api = False
    sanctioned = {json.dumps(_DNS, sort_keys=True)}
    endpoints = {
        json.dumps(_control(config, labels), sort_keys=True)
        for labels in (config.api_labels, config.gateway_labels)
    }
    for direction, key in (("ingress", "from"), ("egress", "to")):
        for rule in spec.get(direction, []):
            for peer in rule.get(key, [{}]):
                labels = peer.get("podSelector", {}).get("matchLabels", {})
                if set(peer) == {"podSelector"} and labels.get(TASK_LABEL) == task:
                    peers.add(labels[ROLE_LABEL])
                elif direction == "ingress":
                    # Anything outside its own task that may connect in counts as egress too.
                    egress = True
                elif json.dumps(peer, sort_keys=True) in endpoints or (
                    "ipBlock" in peer and peer["ipBlock"].get("cidr") in config.s3_cidrs
                ):
                    api = True
                elif json.dumps(peer, sort_keys=True) not in sanctioned:
                    egress = True
    return peers, network, egress, api
