import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from records import EVALUATOR_IMAGE, IMAGE, engine_task, kernel_task, report_key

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
            "engine": {"command": ["vllm", "serve"]},
            "evaluator": {"uploads": {"report.json": "https://s3.example/report?signed"}},
        }
    )
    pods = dict(engine.pods)
    pods["engine"] = pods["engine"].model_copy(
        update={"data": {"/data/model": "weights/qwen3-0.6b"}, "shm_mb": 8192, "cpus": 16.0}
    )
    return {
        "aa": engine.model_copy(update={"pods": pods}),
        "integration": engine.model_copy(update={"kind": "integration"}),
        "kernel": kernel_task(),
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
    engine, evaluator = template(documents, "engine"), template(documents, "evaluator")
    (term,) = evaluator["spec"]["affinity"]["podAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]

    assert documents["jobset.yaml"]["spec"]["successPolicy"]["targetReplicatedJobs"] == [
        "evaluator"
    ]
    assert engine["spec"]["nodeSelector"] == {POOL_LABEL: "bench"}
    assert engine["spec"]["containers"][0]["resources"]["limits"][BENCH_SLOT] == 1
    assert evaluator["spec"]["nodeSelector"] == {POOL_LABEL: "cpu"}
    assert GPU not in evaluator["spec"]["containers"][0]["resources"]["limits"]
    assert "tolerations" not in evaluator["spec"]
    assert term["topologyKey"] == "topology.kubernetes.io/zone"
    assert term["labelSelector"]["matchLabels"]["swiftarena.dev/role"] == "engine"


def test_integration_runs_its_engine_on_the_dev_pool() -> None:
    engine = template(docs(render(TASKS["integration"], CONFIG)), "engine")

    assert engine["spec"]["nodeSelector"] == {POOL_LABEL: "dev"}
    assert BENCH_SLOT not in engine["spec"]["containers"][0]["resources"]["limits"]


def test_each_pods_secret_holds_only_its_own_part_of_the_task() -> None:
    documents = docs(render(TASKS["aa"], CONFIG))

    engine = json.loads(documents["secret-engine.yaml"]["stringData"]["task.json"])
    evaluator = json.loads(documents["secret-evaluator.yaml"]["stringData"]["task.json"])

    assert engine["secret"] == {"engine": {"command": ["vllm", "serve"]}}
    assert list(evaluator["secret"]) == ["evaluator"]
    assert "https://s3.example" not in documents["secret-engine.yaml"]["stringData"]["task.json"]


def test_a_kernel_pod_has_no_network_and_an_engine_pod_admits_only_its_evaluator() -> None:
    kernel = pod_facts(render(TASKS["kernel"], CONFIG), CONFIG)["kernel"]
    stage = pod_facts(render(TASKS["aa"], CONFIG), CONFIG)

    assert (kernel.network, kernel.egress, kernel.api) == (False, False, False)
    assert stage["engine"].peers == {"evaluator"}
    assert (stage["engine"].egress, stage["engine"].api) == (False, False)
    assert (stage["evaluator"].egress, stage["evaluator"].api) == (False, True)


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
    documents["policy-engine.yaml"]["spec"]["egress"] = [
        {"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}
    ]


def keep_capabilities(documents: dict[str, Any]) -> None:
    template(documents, "engine")["spec"]["containers"][0]["securityContext"]["capabilities"] = {}


def mount_token(documents: dict[str, Any]) -> None:
    template(documents, "engine")["spec"]["automountServiceAccountToken"] = True


def run_as_root(documents: dict[str, Any]) -> None:
    template(documents, "engine")["spec"]["securityContext"]["runAsUser"] = 0


def more_gpus(documents: dict[str, Any]) -> None:
    template(documents, "engine")["spec"]["containers"][0]["resources"]["limits"][GPU] = 2


def drop_policy(documents: dict[str, Any]) -> None:
    del documents["policy-kernel.yaml"]


def open_ingress(documents: dict[str, Any]) -> None:
    documents["policy-engine.yaml"]["spec"]["ingress"].append(
        {"from": [{"ipBlock": {"cidr": "10.0.0.0/8"}}]}
    )


@pytest.mark.parametrize(
    ("kind", "change", "rule"),
    [
        ("aa", open_egress, "engine: has egress"),
        ("aa", open_ingress, "engine: has egress"),
        ("aa", keep_capabilities, "engine: keeps Linux capabilities"),
        ("aa", mount_token, "engine: holds a Kubernetes API token"),
        ("aa", run_as_root, "engine: runs as root"),
        ("aa", more_gpus, "engine: gets 2 devices, not 1"),
        ("kernel", drop_policy, "kernel: has egress"),
    ],
    ids=["egress", "ingress", "capabilities", "token", "root", "devices", "no-policy"],
)
def test_a_tampered_manifest_is_refused_by_rule(kind: str, change: Any, rule: str) -> None:
    task = TASKS[kind]

    with pytest.raises(ManifestError, match=rule):
        check_pods(task, pod_facts(tampered(kind, change), CONFIG))


def test_the_images_are_the_tasks_own() -> None:
    facts = pod_facts(render(TASKS["aa"], CONFIG), CONFIG)

    assert (facts["engine"].image, facts["evaluator"].image) == (IMAGE, EVALUATOR_IMAGE)
