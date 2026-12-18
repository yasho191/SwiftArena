import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from records import EVALUATOR_IMAGE, IMAGE, engine_task, report_key

from swiftarena.errors import ManifestError
from swiftarena.executors import Container, TaskSpec, check_pods
from swiftarena.executors.kubernetes import BENCH_SLOT, GPU, POOL_LABEL, pod_facts, render
from swiftarena.executors.records import KubernetesConfig

GOLDEN = Path(__file__).parent / "golden" / "kubernetes"
CONFIG = KubernetesConfig(
    namespace="sa-team-a", s3_cidrs=["52.216.0.0/15"], staging_cidrs=["10.0.9.10/32"]
)


def single(kind: str, pod: str, devices: int = 0, **secret: Any) -> TaskSpec:
    return TaskSpec(
        key=report_key(kind),
        kind=kind,  # type: ignore[arg-type]
        attempt=1,
        pods={pod: Container(image=IMAGE, command=["worker", "run"], devices=devices)},  # type: ignore[dict-item]
        deadline_s=600,
        secret=secret,
    )


def golden_tasks() -> dict[str, TaskSpec]:
    """One task of every kind, whose manifests are golden files."""
    engine = engine_task(
        secret={
            "experiment": {"command": ["vllm", "serve"]},
            "evaluator": {"uploads": {"report.json": "https://s3.example/report?signed"}},
        }
    )
    pods = dict(engine.pods)
    pods["experiment"] = pods["experiment"].model_copy(
        update={"data": {"/data/model": "weights/qwen3-0.6b"}, "shm_mb": 8192, "cpus": 16.0}
    )
    return {
        "aa": engine.model_copy(update={"pods": pods}),
        "integration": engine.model_copy(update={"kind": "integration"}),
        "static": single("static", "static"),
        "baseline": single("baseline", "baseline", devices=1),
        "stage-data": single("stage-data", "staging"),
        "session": single("session", "researcher", devices=1),
    }


TASKS = golden_tasks()


def docs(manifests: dict[str, str]) -> dict[str, Any]:
    return {name: yaml.safe_load(text) for name, text in manifests.items()}


def dump(documents: dict[str, Any]) -> dict[str, str]:
    return {name: yaml.safe_dump(doc, sort_keys=False) for name, doc in documents.items()}


def template(documents: dict[str, Any], pod: str) -> dict[str, Any]:
    if "jobset.yaml" in documents:
        jobs = documents["jobset.yaml"]["spec"]["replicatedJobs"]
        (job,) = [job for job in jobs if job["name"] == pod]
        return job["template"]["spec"]["template"]  # type: ignore[no-any-return]
    return documents["job.yaml"]["spec"]["template"]  # type: ignore[no-any-return]


@pytest.mark.parametrize("kind", sorted(TASKS))
def test_every_kind_renders_pods_that_keep_their_class_rules(kind: str) -> None:
    task = TASKS[kind]

    check_pods(task, pod_facts(render(task, CONFIG), CONFIG))


@pytest.mark.parametrize("kind", sorted(TASKS))
def test_the_manifests_match_their_golden_files(kind: str) -> None:
    rendered = render(TASKS[kind], CONFIG)
    committed = {path.name: path.read_text(encoding="utf-8") for path in (GOLDEN / kind).iterdir()}

    assert rendered == committed, "the manifests changed: run scripts/render_golden.py"


def test_an_engine_stage_is_one_jobset_with_the_evaluator_on_the_cpu_pool_in_its_zone() -> None:
    documents = docs(render(TASKS["aa"], CONFIG))
    experiment, evaluator = template(documents, "experiment"), template(documents, "evaluator")
    (term,) = evaluator["spec"]["affinity"]["podAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]

    assert documents["jobset.yaml"]["spec"]["successPolicy"]["targetReplicatedJobs"] == [
        "evaluator"
    ]
    assert experiment["spec"]["nodeSelector"] == {POOL_LABEL: "bench"}
    assert experiment["spec"]["containers"][0]["resources"]["limits"][BENCH_SLOT] == 1
    assert evaluator["spec"]["nodeSelector"] == {POOL_LABEL: "cpu"}
    assert GPU not in evaluator["spec"]["containers"][0]["resources"]["limits"]
    assert "tolerations" not in evaluator["spec"]
    assert term["topologyKey"] == "topology.kubernetes.io/zone"
    assert term["labelSelector"]["matchLabels"]["swiftarena.dev/role"] == "experiment"


def test_integration_runs_its_engine_on_the_dev_pool() -> None:
    experiment = template(docs(render(TASKS["integration"], CONFIG)), "experiment")

    assert experiment["spec"]["nodeSelector"] == {POOL_LABEL: "dev"}
    assert BENCH_SLOT not in experiment["spec"]["containers"][0]["resources"]["limits"]


def test_each_pods_secret_holds_only_its_own_part_of_the_task() -> None:
    documents = docs(render(TASKS["aa"], CONFIG))

    experiment = json.loads(documents["secret-experiment.yaml"]["stringData"]["task.json"])
    evaluator = json.loads(documents["secret-evaluator.yaml"]["stringData"]["task.json"])

    assert experiment["secret"] == {"experiment": {"command": ["vllm", "serve"]}}
    assert list(evaluator["secret"]) == ["evaluator"]
    assert (
        "https://s3.example" not in documents["secret-experiment.yaml"]["stringData"]["task.json"]
    )


def test_an_experiment_pod_admits_only_its_evaluator_and_reaches_nothing() -> None:
    stage = pod_facts(render(TASKS["aa"], CONFIG), CONFIG)

    assert stage["experiment"].peers == {"evaluator"}
    assert (stage["experiment"].egress, stage["experiment"].api) == (False, False)


def test_only_staging_has_an_aws_role_and_a_way_out() -> None:
    facts = {kind: pod_facts(render(task, CONFIG), CONFIG) for kind, task in TASKS.items()}

    staging = facts["stage-data"]["staging"]
    others = [f for kind, pods in facts.items() for f in pods.values() if kind != "stage-data"]
    assert (staging.aws_role, staging.egress) == (True, True)
    assert not any(f.aws_role or f.egress for f in others)


def test_a_researcher_reaches_the_api_with_a_token_the_kubernetes_api_refuses() -> None:
    researcher = template(docs(render(TASKS["session"], CONFIG)), "researcher")
    facts = pod_facts(render(TASKS["session"], CONFIG), CONFIG)["researcher"]
    (token,) = [
        source["serviceAccountToken"]
        for volume in researcher["spec"]["volumes"]
        for source in volume.get("projected", {}).get("sources", [])
    ]

    assert token["audience"] == "swiftarena-api"
    assert (facts.api, facts.kubernetes_token, facts.read_only_root) == (True, False, False)


def tampered(kind: str, change: Any) -> dict[str, str]:
    documents = docs(render(TASKS[kind], CONFIG))
    change(documents)
    return dump(documents)


def open_egress(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["egress"] = [
        {"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}
    ]


def keep_capabilities(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["containers"][0]["securityContext"][
        "capabilities"
    ] = {}


def mount_token(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["automountServiceAccountToken"] = True


def run_as_root(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["securityContext"]["runAsUser"] = 0


def more_gpus(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["containers"][0]["resources"]["limits"][GPU] = 2


def drop_policy(documents: dict[str, Any]) -> None:
    del documents["policy-experiment.yaml"]


def open_ingress(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["ingress"].append(
        {"from": [{"ipBlock": {"cidr": "10.0.0.0/8"}}]}
    )


@pytest.mark.parametrize(
    ("kind", "change", "rule"),
    [
        ("aa", open_egress, "experiment: has egress"),
        ("aa", open_ingress, "experiment: has egress"),
        ("aa", keep_capabilities, "experiment: keeps Linux capabilities"),
        ("aa", mount_token, "experiment: holds a Kubernetes API token"),
        ("aa", run_as_root, "experiment: runs as root"),
        ("aa", more_gpus, "experiment: gets 2 devices, not 1"),
        ("aa", drop_policy, "experiment: has egress"),
    ],
    ids=["egress", "ingress", "capabilities", "token", "root", "devices", "no-policy"],
)
def test_a_tampered_manifest_is_refused_by_rule(kind: str, change: Any, rule: str) -> None:
    task = TASKS[kind]

    with pytest.raises(ManifestError, match=rule):
        check_pods(task, pod_facts(tampered(kind, change), CONFIG))


def test_the_images_are_the_tasks_own() -> None:
    facts = pod_facts(render(TASKS["aa"], CONFIG), CONFIG)

    assert (facts["experiment"].image, facts["evaluator"].image) == (IMAGE, EVALUATOR_IMAGE)


def another_namespace(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["metadata"]["namespace"] = "other"


def a_second_open_policy(documents: dict[str, Any]) -> None:
    extra = json.loads(json.dumps(documents["policy-experiment.yaml"]))
    extra["metadata"]["name"] += "-open"
    extra["spec"]["egress"] = [{}]
    documents["policy-extra.yaml"] = extra


def an_open_policy_listed_first(documents: dict[str, Any]) -> None:
    a_second_open_policy(documents)
    extra = documents.pop("policy-extra.yaml")
    rest = dict(documents)
    documents.clear()
    documents.update({"policy-extra.yaml": extra, **rest})


def a_policy_for_every_pod(documents: dict[str, Any]) -> None:
    extra = json.loads(json.dumps(documents["policy-experiment.yaml"]))
    extra["metadata"]["name"] += "-all"
    extra["spec"]["podSelector"] = {}
    extra["spec"]["egress"] = [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}]
    documents["policy-all.yaml"] = extra


def mount_the_evaluators_secret(documents: dict[str, Any]) -> None:
    spec = template(documents, "experiment")["spec"]
    spec["volumes"].append(
        {"name": "loot", "secret": {"secretName": "sa-9f9f9f9f9f9f-1-evaluator"}}
    )
    spec["containers"][0]["volumeMounts"].append(
        {"name": "loot", "mountPath": "/loot", "readOnly": True}
    )


def mount_a_token_secret(documents: dict[str, Any]) -> None:
    spec = template(documents, "experiment")["spec"]
    spec["volumes"].append({"name": "token", "secret": {"secretName": "default-token"}})


def host_network(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["hostNetwork"] = True


def host_path(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["volumes"].append(
        {"name": "host", "hostPath": {"path": "/"}}
    )


def an_init_container(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["initContainers"] = [
        {"name": "x", "image": IMAGE, "securityContext": {"privileged": True}}
    ]


def a_hidden_second_template(documents: dict[str, Any]) -> None:
    jobs = documents["jobset.yaml"]["spec"]["replicatedJobs"]
    shadow = json.loads(json.dumps(jobs[0]))
    shadow["name"] = "shadow"
    shadow["template"]["spec"]["template"]["spec"]["containers"][0]["securityContext"][
        "privileged"
    ] = True
    jobs.insert(0, shadow)


def add_a_capability(documents: dict[str, Any]) -> None:
    container = template(documents, "experiment")["spec"]["containers"][0]
    container["securityContext"]["capabilities"]["add"] = ["NET_ADMIN"]


def a_local_seccomp_profile(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["securityContext"]["seccompProfile"] = {
        "type": "Localhost",
        "localhostProfile": "anything.json",
    }


def dns_for_the_candidate(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["egress"] = [
        {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                    },
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
            "ports": [{"protocol": "UDP", "port": 53}],
        }
    ]


def dns_on_every_port(documents: dict[str, Any]) -> None:
    for rule in documents["policy-evaluator.yaml"]["spec"]["egress"]:
        if "ipBlock" not in json.dumps(rule) and "experiment" not in json.dumps(rule):
            del rule["ports"]


def s3_on_every_port(documents: dict[str, Any]) -> None:
    for rule in documents["policy-evaluator.yaml"]["spec"]["egress"]:
        if "ipBlock" in json.dumps(rule):
            del rule["ports"]


def a_second_workload(documents: dict[str, Any]) -> None:
    documents["job.yaml"] = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": "extra", "namespace": "sa-team-a"},
        "spec": {"template": template(documents, "experiment")},
    }


def a_config_map(documents: dict[str, Any]) -> None:
    documents["extra.yaml"] = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "x", "namespace": "sa-team-a"},
    }


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (another_namespace, "outside sa-team-a"),
        (a_second_open_policy, "experiment: has egress"),
        (an_open_policy_listed_first, "experiment: has egress"),
        (a_policy_for_every_pod, "has egress"),
        (mount_the_evaluators_secret, "experiment: the volume 'loot'"),
        (mount_a_token_secret, "experiment: the volume 'token'"),
        (host_network, "experiment: the pod sets hostNetwork"),
        (host_path, "experiment: the volume 'host'"),
        (an_init_container, "experiment: the pod sets initContainers"),
        (a_hidden_second_template, "experiment: the workload holds two templates"),
        (add_a_capability, "experiment: keeps Linux capabilities"),
        (a_local_seccomp_profile, "experiment: runs under the Localhost seccomp"),
        (dns_for_the_candidate, "experiment: has egress"),
        (dns_on_every_port, "evaluator: has egress"),
        (s3_on_every_port, "evaluator: has egress"),
        (a_second_workload, "one JobSet or Job, not 2"),
        (a_config_map, "a 'ConfigMap' is not a manifest a task may hold"),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_manifest_the_reading_doesnt_understand_is_refused(change: Any, error: str) -> None:
    task = TASKS["aa"]

    with pytest.raises(ManifestError, match=error):
        check_pods(task, pod_facts(tampered("aa", change), CONFIG))


@pytest.mark.parametrize(
    "fields",
    [
        {"s3_cidrs": ["not-a-cidr"]},
        {"s3_cidrs": ["52.216.0.1/15"]},
        {"s3_cidrs": []},
        {"namespace": "Team A"},
        {"staging_cidrs": ["10.0.0.0/33"]},
    ],
    ids=["cidr", "host-bits", "no-s3", "namespace", "prefix"],
)
def test_a_bad_config_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        KubernetesConfig.model_validate(
            {"namespace": "sa-team-a", "s3_cidrs": ["52.216.0.0/15"], **fields}
        )


def test_the_stage_has_one_deadline_and_each_job_its_own() -> None:
    jobset = docs(render(TASKS["aa"], CONFIG))["jobset.yaml"]

    assert jobset["spec"]["activeDeadlineSeconds"] == 600
    assert {
        job["template"]["spec"]["activeDeadlineSeconds"] for job in jobset["spec"]["replicatedJobs"]
    } == {600}
