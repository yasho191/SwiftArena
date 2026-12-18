"""A task's Kubernetes manifests, and the facts each pod's manifests give it, read back.

An engine stage is one JobSet: the experiment pod, which serves the candidate's image, on a
GPU node, and the evaluator on the CPU pool, in the experiment pod's zone. Every other task is
one Job. Each pod gets a Secret that holds only its own part of the task, and a NetworkPolicy
that names everything it may reach.
`pod_facts` reads those manifests back, so the pod-class rules check what was rendered.
"""

import json
from collections.abc import Mapping
from typing import Any, cast

from swiftarena.errors import ManifestError
from swiftarena.executors.base import CONTROL_PORT, ENGINE_PORT, PodFacts
from swiftarena.executors.records import (
    GROUPS,
    PODS,
    Container,
    KubernetesConfig,
    PodName,
    TaskSpec,
    task_label,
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
# Where a pod with a Pod Identity association gets its credentials: the node's agent.
POD_IDENTITY_AGENT = "169.254.170.23/32"
POD_IDENTITY_PORT = 80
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


def pod_facts(
    task: TaskSpec, manifests: Mapping[str, str], config: KubernetesConfig
) -> dict[str, PodFacts]:
    """Each pod's facts, read from the workload's pod templates and every NetworkPolicy that
    selects it, as Kubernetes combines them.

    The reading is closed: a document of another kind or namespace, a second workload or a
    second template for one pod, and any pod field, container field, volume, or policy shape
    it doesn't understand raise `ManifestError`, rather than pass unread. It is bound to `task`:
    names, labels, Secrets, and data mounts must be the ones this attempt of this task has.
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
    name, own = _identity(workload, task, config)
    templates: dict[PodName, dict[str, Any]] = {}
    for template in _templates(workload):
        role = _template_role(template, own)
        if role in templates:
            raise ManifestError(f"{role}: the workload holds two templates for it")
        templates[role] = template
    owners = [_check_secret(doc, task, templates) for doc in docs if doc["kind"] == "Secret"]
    if sorted(owners) != sorted(templates):
        raise ManifestError(f"the Secrets are {sorted(owners)}'s, not one for each pod")
    policies = [doc for doc in docs if doc["kind"] == "NetworkPolicy"]
    for policy in policies:
        _check_policy(policy)
    return {
        role: _facts(role, name, template, task, policies, config)
        for role, template in templates.items()
    }


_KINDS = frozenset({"JobSet", "Job", "Secret", "NetworkPolicy"})
_API_VERSIONS = {"JobSet": "jobset.x-k8s.io/v1alpha2", "Job": "batch/v1"}
_JOB_FIELDS = frozenset(
    {"suspend", "backoffLimit", "activeDeadlineSeconds", "ttlSecondsAfterFinished", "template"}
)
_JOBSET_FIELDS = frozenset(
    {"suspend", "activeDeadlineSeconds", "successPolicy", "failurePolicy", "replicatedJobs"}
)
_REPLICATED_JOB_FIELDS = frozenset({"name", "replicas", "template"})
_POLICY_SPEC_FIELDS = frozenset({"podSelector", "policyTypes", "ingress", "egress"})
_PEER_FIELDS = frozenset({"podSelector", "namespaceSelector", "ipBlock"})
_PORT_FIELDS = frozenset({"protocol", "port", "endPort"})
_JOB_TEMPLATE_FIELDS = frozenset({"backoffLimit", "activeDeadlineSeconds", "template"})
_DO_NOT_DISRUPT = {"karpenter.sh/do-not-disrupt": "true"}
_BENCH_TOLERATION = {"key": BENCH_TAINT, "value": "true", "effect": "NoSchedule"}
_ZONE = "topology.kubernetes.io/zone"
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


def _closed(what: str, value: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ManifestError(f"{what} sets {', '.join(unknown)}, which a task may not")


def _identity(
    doc: dict[str, Any], task: TaskSpec, config: KubernetesConfig
) -> tuple[str, dict[str, str]]:
    """The workload's name and its pods' task labels, which must be this attempt's; and the
    workload must start suspended, for Kueue to admit it."""
    _closed(doc["kind"], doc, frozenset({"apiVersion", "kind", "metadata", "spec"}))
    if doc.get("apiVersion") != _API_VERSIONS[doc["kind"]]:
        raise ManifestError(f"a {doc['kind']} is {_API_VERSIONS[doc['kind']]}")
    own = {TASK_LABEL: task_label(task.key.task), ATTEMPT_LABEL: str(task.attempt)}
    metadata = doc["metadata"]
    _closed("the workload's metadata", metadata, frozenset({"name", "namespace", "labels"}))
    if metadata.get("name") != task.name:
        raise ManifestError(f"the workload {metadata.get('name')!r} isn't {task.name}")
    if metadata.get("labels") != {**own, QUEUE_LABEL: config.queue}:
        raise ManifestError(f"the workload's labels aren't {task.name}'s")
    if doc["spec"].get("suspend") is not True:
        raise ManifestError("the workload doesn't start suspended")
    return task.name, own


def _templates(doc: dict[str, Any]) -> list[dict[str, Any]]:
    spec = doc["spec"]
    if doc["kind"] == "Job":
        _closed("the Job", spec, _JOB_FIELDS)
        return [spec["template"]]
    _closed("the JobSet", spec, _JOBSET_FIELDS)
    templates = []
    for job in spec["replicatedJobs"]:
        _closed("a replicated job", job, _REPLICATED_JOB_FIELDS)
        if job.get("replicas", 1) != 1:
            raise ManifestError("every replicated job runs one pod")
        _closed("a replicated job's template", job["template"], frozenset({"spec"}))
        _closed("a replicated job's Job", job["template"]["spec"], _JOB_TEMPLATE_FIELDS)
        templates.append(job["template"]["spec"]["template"])
    return templates


def _template_role(template: dict[str, Any], own: Mapping[str, str]) -> PodName:
    """The pod's role; its labels must be its task's, its attempt's, and a known role's."""
    metadata = template.get("metadata", {})
    _closed("a pod template's metadata", metadata, frozenset({"labels", "annotations"}))
    labels = metadata.get("labels", {})
    role = labels.get(ROLE_LABEL)
    if role not in GROUPS:
        raise ManifestError(f"a pod template has the role {role!r}, which isn't a task's pod")
    if labels != {**own, ROLE_LABEL: role}:
        raise ManifestError(f"{role}: the pod's labels aren't exactly its task's")
    annotations = metadata.get("annotations", {})
    if annotations and (annotations != _DO_NOT_DISRUPT or GROUPS[role] != "experiment"):
        raise ManifestError(f"{role}: the pod's annotations aren't ones a task's pod may carry")
    return cast(PodName, role)


def _check_secret(doc: dict[str, Any], task: TaskSpec, templates: Mapping[PodName, Any]) -> str:
    """A Secret is one pod's, and holds the task with that pod's part of its secret and nothing
    else; its owner is returned."""
    _closed("a Secret", doc, frozenset({"apiVersion", "kind", "metadata", "type", "stringData"}))
    secret = doc["metadata"].get("name", "")
    owner = next((role for role in templates if secret == f"{task.name}-{role}"), None)
    if owner is None or doc.get("apiVersion") != "v1" or doc.get("type") != "Opaque":
        raise ManifestError(f"the Secret {secret!r} isn't one of this task's pods' Secrets")
    data = doc.get("stringData", {})
    if set(data) != {"task.json"}:
        raise ManifestError(f"{owner}: its Secret holds {sorted(data)}, not task.json alone")
    try:
        held = json.loads(data["task.json"])
    except ValueError:
        held = None
    if held != own_part(task, owner):
        raise ManifestError(
            f"{owner}: its Secret holds more or other than its own part of the task"
        )
    return owner


def _check_policy(doc: dict[str, Any]) -> None:
    _closed("a NetworkPolicy", doc, frozenset({"apiVersion", "kind", "metadata", "spec"}))
    if doc.get("apiVersion") != "networking.k8s.io/v1":
        raise ManifestError("a NetworkPolicy is networking.k8s.io/v1")
    spec = doc.get("spec", {})
    _closed("a NetworkPolicy", spec, _POLICY_SPEC_FIELDS)
    for direction, key in (("ingress", "from"), ("egress", "to")):
        for rule in spec.get(direction, []):
            _closed(f"an {direction} rule", rule, frozenset({key, "ports"}))
            for peer in rule.get(key) or []:
                _closed(f"an {direction} peer", peer, _PEER_FIELDS)
            for port in rule.get("ports") or []:
                _closed(f"an {direction} port", port, _PORT_FIELDS)


def _labels(task: TaskSpec, pod: str) -> dict[str, str]:
    return {
        TASK_LABEL: task_label(task.key.task),
        ATTEMPT_LABEL: str(task.attempt),
        ROLE_LABEL: pod,
    }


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
        "serviceAccountName": service_account(task, config, pod),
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
        spec["tolerations"] = [dict(_BENCH_TOLERATION)]
    if pod == "evaluator":
        experiment = {**_labels(task, "experiment")}
        spec["affinity"] = {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {"labelSelector": {"matchLabels": experiment}, "topologyKey": _ZONE}
                ]
            }
        }
    metadata: dict[str, Any] = {"labels": _labels(task, pod)}
    if GROUPS[pod] == "experiment":
        metadata["annotations"] = dict(_DO_NOT_DISRUPT)
    return {"metadata": metadata, "spec": spec}


def _workload_metadata(task: TaskSpec, config: KubernetesConfig) -> dict[str, Any]:
    return {
        "name": task.name,
        "namespace": config.namespace,
        "labels": {
            TASK_LABEL: task_label(task.key.task),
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


def own_part(task: TaskSpec, pod: str) -> Any:
    """The task as `pod`'s Secret holds it: with only that pod's part of the task's secret."""
    own = task.model_copy(update={"secret": {pod: task.secret[pod]} if pod in task.secret else {}})
    return own.model_dump(mode="json")


def _secret(task: TaskSpec, config: KubernetesConfig, pod: PodName) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"{task.name}-{pod}",
            "namespace": config.namespace,
            "labels": _labels(task, pod),
        },
        "type": "Opaque",
        "stringData": {"task.json": json.dumps(own_part(task, pod), sort_keys=True)},
    }


def service_account(task: TaskSpec, config: KubernetesConfig, pod: str) -> str:
    """A researcher runs as its campaign's account, which Pod Identity maps to a role that reaches
    only that campaign's prefix and repository; staging as the staging account; every other pod
    as the task account, which no role is mapped to."""
    if pod == "researcher":
        return task.key.campaign
    return config.staging_service_account if pod == "staging" else config.task_service_account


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
            _cidrs(config.s3_cidrs, 443),
            _cidrs(config.registry_cidrs, 443),
            _cidrs([POD_IDENTITY_AGENT], POD_IDENTITY_PORT),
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
        egress = [
            dns,
            _cidrs(config.s3_cidrs, 443),
            _cidrs([POD_IDENTITY_AGENT], POD_IDENTITY_PORT),
        ]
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
    role: PodName,
    name: str,
    template: dict[str, Any],
    task: TaskSpec,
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
    for item in container.get("env", []):
        if set(item) != {"name", "value"} or not isinstance(item["value"], str):
            raise ManifestError(f"{role}: the env {item.get('name')!r} isn't a plain value")
    labels = template["metadata"]["labels"]
    _check_placement(role, labels, spec, config)
    volumes = {volume["name"]: volume for volume in spec.get("volumes", [])}
    for volume in volumes.values():
        _check_volume(role, name, volume, config)
    for mount in container.get("volumeMounts", []):
        volume = volumes.get(mount["name"])
        if volume is None:
            raise ManifestError(f"{role}: it mounts {mount['name']!r}, which isn't a volume")
        if ("persistentVolumeClaim" in volume or "secret" in volume) and not mount.get("readOnly"):
            raise ManifestError(f"{role}: it mounts {mount['name']!r} writable")
    claims = {name_ for name_, volume in volumes.items() if "persistentVolumeClaim" in volume}
    data = {
        mount["mountPath"]: mount.get("subPath")
        for mount in container.get("volumeMounts", [])
        if mount["name"] in claims
    }
    if data != dict(task.pods[role].data):
        raise ManifestError(f"{role}: it mounts the data {data}, not its task's")
    account = service_account(task, config, role)
    if spec.get("serviceAccountName") != account:
        raise ManifestError(f"{role}: it runs as {spec.get('serviceAccountName')!r}, not {account}")
    security = {**spec.get("securityContext", {}), **container.get("securityContext", {})}
    capabilities = security.get("capabilities", {})
    user, group = security.get("runAsUser"), security.get("runAsGroup")
    tokens = [
        source["serviceAccountToken"]
        for volume in volumes.values()
        for source in volume.get("projected", {}).get("sources", [])
    ]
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
        aws_role=spec.get("serviceAccountName") != config.task_service_account,
        devices=int(limits.get(GPU, 0)),
    )


def _check_placement(
    role: PodName, labels: Mapping[str, str], spec: dict[str, Any], config: KubernetesConfig
) -> None:
    """A pod runs on its group's pool: evaluators on the CPU pool, the rest on the dev or the
    bench pool. Only a bench pod tolerates the bench taint, and only the evaluator has an
    affinity: to its own experiment pod's zone."""
    pools = (
        {config.cpu_pool} if GROUPS[role] == "evaluator" else {config.dev_pool, config.bench_pool}
    )
    selector = spec.get("nodeSelector", {})
    if set(selector) != {POOL_LABEL} or selector[POOL_LABEL] not in pools:
        raise ManifestError(f"{role}: the pod selects the nodes {selector}, not its group's pool")
    bench = selector[POOL_LABEL] == config.bench_pool
    if spec.get("tolerations", []) != ([_BENCH_TOLERATION] if bench else []):
        raise ManifestError(f"{role}: the pod tolerates taints its pool doesn't carry")
    expected: dict[str, Any] | None = None
    if role == "evaluator":
        experiment = {**labels, ROLE_LABEL: "experiment"}
        expected = {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {"labelSelector": {"matchLabels": experiment}, "topologyKey": _ZONE}
                ]
            }
        }
    if spec.get("affinity") != expected:
        raise ManifestError(f"{role}: the pod's affinity isn't the one its role has")


def _check_volume(role: str, name: str, volume: dict[str, Any], config: KubernetesConfig) -> None:
    """Allow only the pod's own Secret, scratch space, the read-only data claim, and, for a
    researcher, the API's projected token; anything else could reach another pod's secret, a
    token, or the host."""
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
        and role == "researcher"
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
    own = {key: labels[key] for key in (TASK_LABEL, ATTEMPT_LABEL)}
    # A candidate may be connected to, never connect out; a trusted pod the other way round.
    inward = role in _CANDIDATES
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
                    peer_role = _same_task_role(peer, own)
                    if peer_role is not None and (direction == "ingress") == inward:
                        peers.add(peer_role)
                    elif direction == "ingress":
                        # Anything outside its own task that may connect in counts as egress too.
                        egress = True
                    elif (encoded in endpoints and _only(ports, "TCP", endpoints[encoded])) or (
                        set(peer) == {"ipBlock"} and _aws(role, peer["ipBlock"], ports, config)
                    ):
                        api = True
                    elif encoded == dns and role not in _CANDIDATES and _dns_only(ports):
                        pass
                    else:
                        egress = True
    return peers, network, egress, api


def _same_task_role(peer: Mapping[str, Any], own: Mapping[str, str]) -> str | None:
    """The role a peer names, when it names exactly one pod of this same attempt."""
    selector = peer.get("podSelector") or {}
    if set(peer) != {"podSelector"} or set(selector) != {"matchLabels"}:
        return None
    labels = selector["matchLabels"]
    if set(labels) != {TASK_LABEL, ATTEMPT_LABEL, ROLE_LABEL}:
        return None
    if any(labels[key] != value for key, value in own.items()):
        return None
    return str(labels[ROLE_LABEL])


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


# The AWS endpoints a role may reach beyond S3: ECR for researchers, who push images, and the
# Pod Identity agent for the roles that hold an AWS role.
_REGISTRY_ROLES = frozenset({"researcher"})
_CREDENTIAL_ROLES = frozenset({"researcher", "staging"})


def _aws(
    role: str, block: dict[str, Any], ports: list[dict[str, Any]] | None, config: KubernetesConfig
) -> bool:
    """S3 on 443; ECR on 443 for a researcher; the node's Pod Identity agent on its port for a
    pod with an AWS role; and nothing wider."""
    cidr = block.get("cidr")
    if block.get("except"):
        return False
    if cidr in config.s3_cidrs or (role in _REGISTRY_ROLES and cidr in config.registry_cidrs):
        return _only(ports, "TCP", 443)
    return (
        role in _CREDENTIAL_ROLES
        and cidr == POD_IDENTITY_AGENT
        and _only(ports, "TCP", POD_IDENTITY_PORT)
    )
