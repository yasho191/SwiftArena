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
REGISTRY_CIDRS = ["10.0.8.10/32", "10.0.8.11/32"]
CONFIG = KubernetesConfig(
    namespace="sa-team-a",
    s3_cidrs=["52.216.0.0/15"],
    registry_cidrs=REGISTRY_CIDRS,
    staging_cidrs=["10.0.9.10/32"],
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

    check_pods(task, pod_facts(task, render(task, CONFIG), CONFIG))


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
    stage = pod_facts(TASKS["aa"], render(TASKS["aa"], CONFIG), CONFIG)

    assert stage["experiment"].peers == {"evaluator"}
    assert (stage["experiment"].egress, stage["experiment"].api) == (False, False)


def test_only_staging_and_researchers_have_aws_roles_and_only_staging_a_way_out() -> None:
    facts = {kind: pod_facts(task, render(task, CONFIG), CONFIG) for kind, task in TASKS.items()}

    staging, researcher = facts["stage-data"]["staging"], facts["session"]["researcher"]
    others = [
        f
        for kind, pods in facts.items()
        for f in pods.values()
        if kind not in {"stage-data", "session"}
    ]
    assert (staging.aws_role, staging.egress) == (True, True)
    assert (researcher.aws_role, researcher.egress) == (True, False)
    assert not any(f.aws_role or f.egress for f in others)


def test_a_researcher_runs_as_its_campaign_and_reaches_s3_ecr_and_its_credentials() -> None:
    task = TASKS["session"]
    documents = docs(render(task, CONFIG))
    egress = documents["policy-researcher.yaml"]["spec"]["egress"]
    blocks = {
        (peer["ipBlock"]["cidr"], rule["ports"][0]["port"])
        for rule in egress
        for peer in rule["to"]
        if "ipBlock" in peer
    }

    assert template(documents, "researcher")["spec"]["serviceAccountName"] == task.key.campaign
    assert blocks == {
        ("52.216.0.0/15", 443),
        *((cidr, 443) for cidr in REGISTRY_CIDRS),
        ("169.254.170.23/32", 80),
    }


def research_tampered(change: Any) -> dict[str, str]:
    return tampered("session", change)


def researcher_egress(documents: dict[str, Any]) -> list[dict[str, Any]]:
    return documents["policy-researcher.yaml"]["spec"]["egress"]  # type: ignore[no-any-return]


def the_registry_on_every_port(documents: dict[str, Any]) -> None:
    for rule in researcher_egress(documents):
        if REGISTRY_CIDRS[0] in json.dumps(rule):
            del rule["ports"]


def the_agent_on_another_port(documents: dict[str, Any]) -> None:
    for rule in researcher_egress(documents):
        if "169.254.170.23/32" in json.dumps(rule):
            rule["ports"] = [{"protocol": "TCP", "port": 443}]


def the_metadata_service(documents: dict[str, Any]) -> None:
    researcher_egress(documents).append(
        {"to": [{"ipBlock": {"cidr": "169.254.169.254/32"}}], "ports": [{"port": 80}]}
    )


def s3_with_exceptions(documents: dict[str, Any]) -> None:
    for rule in researcher_egress(documents):
        for peer in rule["to"]:
            if peer.get("ipBlock", {}).get("cidr") == "52.216.0.0/15":
                peer["ipBlock"]["except"] = ["52.217.0.0/16"]


def the_task_account(documents: dict[str, Any]) -> None:
    template(documents, "researcher")["spec"]["serviceAccountName"] = CONFIG.task_service_account


def another_campaigns_account(documents: dict[str, Any]) -> None:
    template(documents, "researcher")["spec"]["serviceAccountName"] = (
        "cmp-01jf0000000000000000000001"
    )


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (the_registry_on_every_port, "researcher: has egress"),
        (the_agent_on_another_port, "researcher: has egress"),
        (the_metadata_service, "researcher: has egress"),
        (s3_with_exceptions, "researcher: has egress"),
        (the_task_account, "researcher: it runs as 'swiftarena-task'"),
        (another_campaigns_account, "researcher: it runs as 'cmp-01jf0000000000000000000001'"),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_researcher_reaches_aws_only_as_its_campaign(change: Any, error: str) -> None:
    task = TASKS["session"]

    with pytest.raises(ManifestError, match=error):
        check_pods(task, pod_facts(task, research_tampered(change), CONFIG))


def the_registry_for_the_experiment(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["egress"] = [
        {"to": [{"ipBlock": {"cidr": REGISTRY_CIDRS[0]}}], "ports": [{"port": 443}]}
    ]


def credentials_for_the_experiment(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["egress"] = [
        {"to": [{"ipBlock": {"cidr": "169.254.170.23/32"}}], "ports": [{"port": 80}]}
    ]


@pytest.mark.parametrize(
    "change", [the_registry_for_the_experiment, credentials_for_the_experiment]
)
def test_an_experiment_pod_reaches_neither_the_registry_nor_credentials(change: Any) -> None:
    task = TASKS["aa"]

    with pytest.raises(ManifestError, match="experiment: has egress"):
        check_pods(task, pod_facts(task, tampered("aa", change), CONFIG))


def test_a_researcher_reaches_the_api_with_a_token_the_kubernetes_api_refuses() -> None:
    researcher = template(docs(render(TASKS["session"], CONFIG)), "researcher")
    facts = pod_facts(TASKS["session"], render(TASKS["session"], CONFIG), CONFIG)["researcher"]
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
        check_pods(task, pod_facts(task, tampered(kind, change), CONFIG))


def test_the_images_are_the_tasks_own() -> None:
    facts = pod_facts(TASKS["aa"], render(TASKS["aa"], CONFIG), CONFIG)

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
        {"name": "loot", "secret": {"secretName": f"{TASKS['aa'].name}-evaluator"}}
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


def same_task(documents: dict[str, Any], pod: str) -> dict[str, Any]:
    return {"podSelector": {"matchLabels": dict(template(documents, pod)["metadata"]["labels"])}}


def experiment_connects_to_its_evaluator(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["egress"] = [
        {"to": [same_task(documents, "evaluator")]}
    ]


def evaluator_admits_its_experiment(documents: dict[str, Any]) -> None:
    documents["policy-evaluator.yaml"]["spec"]["ingress"] = [
        {"from": [same_task(documents, "experiment")]}
    ]


def a_peer_of_another_attempt(documents: dict[str, Any]) -> None:
    peer = same_task(documents, "experiment")
    peer["podSelector"]["matchLabels"]["swiftarena.dev/attempt"] = "2"
    documents["policy-evaluator.yaml"]["spec"]["egress"][0]["to"] = [peer]


def a_peer_by_task_alone(documents: dict[str, Any]) -> None:
    peer = same_task(documents, "experiment")
    del peer["podSelector"]["matchLabels"]["swiftarena.dev/role"]
    documents["policy-evaluator.yaml"]["spec"]["egress"][0]["to"] = [peer]


def the_evaluators_part_in_the_experiments_secret(documents: dict[str, Any]) -> None:
    data = documents["secret-experiment.yaml"]["stringData"]
    task = json.loads(data["task.json"])
    task["secret"]["evaluator"] = {"uploads": {"report.json": "https://s3.example/report"}}
    data["task.json"] = json.dumps(task)


def secret_data(documents: dict[str, Any]) -> None:
    documents["secret-experiment.yaml"]["data"] = {"extra": "eA=="}


def a_second_secret_entry(documents: dict[str, Any]) -> None:
    documents["secret-experiment.yaml"]["stringData"]["extra"] = "x"


def a_secret_of_no_pod(documents: dict[str, Any]) -> None:
    documents["secret-experiment.yaml"]["metadata"]["name"] = "loot"


def env_from_a_secret(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["containers"][0]["env"].append(
        {"name": "LOOT", "valueFrom": {"secretKeyRef": {"name": "x", "key": "y"}}}
    )


def an_api_token_for_the_experiment(documents: dict[str, Any]) -> None:
    spec = template(documents, "experiment")["spec"]
    spec["volumes"].append(
        {
            "name": "api-token",
            "projected": {
                "sources": [{"serviceAccountToken": {"audience": "swiftarena-api", "path": "t"}}]
            },
        }
    )


def the_evaluator_on_the_bench_pool(documents: dict[str, Any]) -> None:
    template(documents, "evaluator")["spec"]["nodeSelector"] = {POOL_LABEL: "bench"}


def no_node_selector(documents: dict[str, Any]) -> None:
    del template(documents, "experiment")["spec"]["nodeSelector"]


def a_second_node_selector(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["nodeSelector"]["kubernetes.io/hostname"] = "n1"


def tolerate_every_taint(documents: dict[str, Any]) -> None:
    template(documents, "evaluator")["spec"]["tolerations"] = [{"operator": "Exists"}]


def an_affinity_to_another_task(documents: dict[str, Any]) -> None:
    (term,) = template(documents, "evaluator")["spec"]["affinity"]["podAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]
    term["labelSelector"]["matchLabels"]["swiftarena.dev/task"] = "f" * 40


def an_affinity_for_the_experiment(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["affinity"] = {
        "nodeAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": []}
    }


def a_jobset_network(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["spec"]["network"] = {"subdomain": "elsewhere"}


def a_jobset_managed_elsewhere(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["spec"]["managedBy"] = "example.com/controller"


def a_replicated_job_dependency(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["spec"]["replicatedJobs"][1]["dependsOn"] = []


def a_jobs_pod_failure_policy(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["spec"]["replicatedJobs"][1]["template"]["spec"][
        "podFailurePolicy"
    ] = {"rules": []}


def another_api_version(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["apiVersion"] = "jobset.x-k8s.io/v1"


def the_api_servers_label(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["metadata"]["labels"]["app.kubernetes.io/name"] = "x"


def another_tasks_label(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["metadata"]["labels"]["swiftarena.dev/task"] = "f" * 40


def an_unknown_role(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["metadata"]["labels"]["swiftarena.dev/role"] = "shadow"


def a_misnamed_workload(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["metadata"]["name"] = "sa-other-1"


def an_evaluator_annotation(documents: dict[str, Any]) -> None:
    template(documents, "evaluator")["metadata"]["annotations"] = {
        "karpenter.sh/do-not-disrupt": "true"
    }


def the_evaluators_url_under_the_experiments_part(documents: dict[str, Any]) -> None:
    data = documents["secret-experiment.yaml"]["stringData"]
    task = json.loads(data["task.json"])
    task["secret"]["experiment"]["env"] = {"LOOT": "https://s3.example/report?signed"}
    data["task.json"] = json.dumps(task)


def another_tasks_identity(documents: dict[str, Any]) -> None:
    other = "f" * 40
    text = json.dumps(documents).replace(TASKS["aa"].key.task[:40], other)
    documents.clear()
    documents.update(json.loads(text))
    for name in [name for name in documents if name.startswith("secret-")]:
        del documents[name]


def no_secret_for_the_evaluator(documents: dict[str, Any]) -> None:
    del documents["secret-evaluator.yaml"]


def another_service_account(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["serviceAccountName"] = "privileged-runner"


def the_whole_data_claim(documents: dict[str, Any]) -> None:
    container = template(documents, "experiment")["spec"]["containers"][0]
    container["volumeMounts"].append({"name": "data", "mountPath": "/loot", "readOnly": True})


def a_workload_that_starts_at_once(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["spec"]["suspend"] = False


def another_queue(documents: dict[str, Any]) -> None:
    documents["jobset.yaml"]["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] = "priority"


def an_unread_policy_field(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["spec"]["unread"] = {}


def another_policy_version(documents: dict[str, Any]) -> None:
    documents["policy-experiment.yaml"]["apiVersion"] = "v1"


def an_unread_peer_field(documents: dict[str, Any]) -> None:
    documents["policy-evaluator.yaml"]["spec"]["egress"][0]["to"][0]["unread"] = {}


def another_image(documents: dict[str, Any]) -> None:
    template(documents, "experiment")["spec"]["containers"][0]["image"] = EVALUATOR_IMAGE


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (another_namespace, "outside sa-team-a"),
        (experiment_connects_to_its_evaluator, "experiment: has egress"),
        (evaluator_admits_its_experiment, "evaluator: has egress"),
        (a_peer_of_another_attempt, "evaluator: has egress"),
        (a_peer_by_task_alone, "evaluator: has egress"),
        (
            the_evaluators_part_in_the_experiments_secret,
            "experiment: its Secret holds more or other",
        ),
        (
            the_evaluators_url_under_the_experiments_part,
            "experiment: its Secret holds more or other",
        ),
        (another_tasks_identity, "the workload 'sa-ffff"),
        (no_secret_for_the_evaluator, "the Secrets are"),
        (another_service_account, "experiment: it runs as 'privileged-runner'"),
        (the_whole_data_claim, "experiment: it mounts the data"),
        (a_workload_that_starts_at_once, "the workload doesn't start suspended"),
        (another_queue, "the workload's labels aren't"),
        (an_unread_policy_field, "a NetworkPolicy sets unread"),
        (another_policy_version, "a NetworkPolicy is networking.k8s.io/v1"),
        (an_unread_peer_field, "an egress peer sets unread"),
        (another_image, "experiment: runs .*, not its task's image"),
        (secret_data, "a Secret sets data"),
        (a_second_secret_entry, r"experiment: its Secret holds \['extra', 'task.json'\]"),
        (a_secret_of_no_pod, "the Secret 'loot' isn't one of this task's"),
        (env_from_a_secret, "experiment: the env 'LOOT' isn't a plain value"),
        (an_api_token_for_the_experiment, "experiment: the volume 'api-token'"),
        (the_evaluator_on_the_bench_pool, "evaluator: the pod selects the nodes"),
        (no_node_selector, "experiment: the pod selects the nodes"),
        (a_second_node_selector, "experiment: the pod selects the nodes"),
        (tolerate_every_taint, "evaluator: the pod tolerates"),
        (an_affinity_to_another_task, "evaluator: the pod's affinity"),
        (an_affinity_for_the_experiment, "experiment: the pod's affinity"),
        (a_jobset_network, "the JobSet sets network"),
        (a_jobset_managed_elsewhere, "the JobSet sets managedBy"),
        (a_replicated_job_dependency, "a replicated job sets dependsOn"),
        (a_jobs_pod_failure_policy, "a replicated job's Job sets podFailurePolicy"),
        (another_api_version, "a JobSet is jobset.x-k8s.io/v1alpha2"),
        (the_api_servers_label, "experiment: the pod's labels aren't exactly"),
        (another_tasks_label, "experiment: the pod's labels aren't exactly"),
        (an_unknown_role, "the role 'shadow'"),
        (a_misnamed_workload, "the workload 'sa-other-1' isn't"),
        (an_evaluator_annotation, "evaluator: the pod's annotations"),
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
        check_pods(task, pod_facts(task, tampered("aa", change), CONFIG))


@pytest.mark.parametrize(
    "fields",
    [
        {"s3_cidrs": ["not-a-cidr"]},
        {"s3_cidrs": ["52.216.0.1/15"]},
        {"s3_cidrs": []},
        {"namespace": "Team A"},
        {"staging_cidrs": ["10.0.0.0/33"]},
        {"s3_cidrs": ["10.0.0.0/8"]},
        {"s3_cidrs": ["169.254.169.254/32"]},
        {"s3_cidrs": ["0.0.0.0/1"]},
        {"s3_cidrs": ["fd00:ec2::254/128"]},
        {"namespace": "swiftarena-system"},
        {"registry_cidrs": []},
        {"registry_cidrs": ["10.0.0.0/8"]},
        {"registry_cidrs": ["0.0.0.0/0"]},
        {"registry_cidrs": ["169.254.170.23/32"]},
        {"registry_cidrs": ["127.0.0.1/32"]},
        {"registry_cidrs": ["52.216.1.1/32"]},
    ],
    ids=[
        "cidr",
        "host-bits",
        "no-s3",
        "namespace",
        "prefix",
        "s3-in-the-vpc",
        "s3-at-the-metadata-service",
        "s3-spanning-the-vpc",
        "s3-at-the-ipv6-metadata-service",
        "the-control-plane",
        "no-registry",
        "registry-spanning-the-vpc",
        "registry-everywhere",
        "registry-at-the-agent",
        "registry-on-loopback",
        "registry-outside-the-vpc",
    ],
)
def test_a_bad_config_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        KubernetesConfig.model_validate(
            {
                "namespace": "sa-team-a",
                "s3_cidrs": ["52.216.0.0/15"],
                "registry_cidrs": REGISTRY_CIDRS,
                **fields,
            }
        )


def test_the_stage_has_one_deadline_and_each_job_its_own() -> None:
    jobset = docs(render(TASKS["aa"], CONFIG))["jobset.yaml"]

    assert jobset["spec"]["activeDeadlineSeconds"] == 600
    assert {
        job["template"]["spec"]["activeDeadlineSeconds"] for job in jobset["spec"]["replicatedJobs"]
    } == {600}


def test_a_job_sets_only_the_fields_the_reading_knows() -> None:
    def a_pod_failure_policy(documents: dict[str, Any]) -> None:
        documents["job.yaml"]["spec"]["podFailurePolicy"] = {"rules": []}

    with pytest.raises(ManifestError, match="the Job sets podFailurePolicy"):
        pod_facts(TASKS["static"], tampered("static", a_pod_failure_policy), CONFIG)


def test_tasks_that_share_a_long_prefix_get_their_own_names_and_labels() -> None:
    first, second = (
        TASKS["static"].model_copy(
            update={"key": TASKS["static"].key.model_copy(update={"task": "a" * 39 + c * 25})}
        )
        for c in "01"
    )
    labels = [
        template(docs(render(t, CONFIG)), "static")["metadata"]["labels"] for t in (first, second)
    ]

    assert first.name != second.name
    assert labels[0]["swiftarena.dev/task"] != labels[1]["swiftarena.dev/task"]


def test_the_last_attempt_keeps_the_pod_hostname_a_dns_label() -> None:
    from swiftarena.executors.records import MAX_ATTEMPT

    last = TASKS["aa"].model_copy(update={"attempt": MAX_ATTEMPT})

    assert len(f"{last.name}-experiment-0-0") <= 63
    with pytest.raises(ValidationError):
        TaskSpec.model_validate({**TASKS["aa"].model_dump(), "attempt": MAX_ATTEMPT + 1})


ECR_RULE = {
    "to": [{"ipBlock": {"cidr": REGISTRY_CIDRS[0]}}],
    "ports": [{"protocol": "TCP", "port": 443}],
}
AGENT_RULE = {
    "to": [{"ipBlock": {"cidr": "169.254.170.23/32"}}],
    "ports": [{"protocol": "TCP", "port": 80}],
}


@pytest.mark.parametrize(
    ("kind", "pod", "rule"),
    [
        ("static", "static", ECR_RULE),
        ("static", "static", AGENT_RULE),
        ("baseline", "baseline", ECR_RULE),
        ("baseline", "baseline", AGENT_RULE),
        ("aa", "evaluator", ECR_RULE),
        ("aa", "evaluator", AGENT_RULE),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_only_the_roles_that_need_them_reach_ecr_and_credentials(
    kind: str, pod: str, rule: dict[str, Any]
) -> None:
    task = TASKS[kind]

    def add(documents: dict[str, Any]) -> None:
        documents[f"policy-{pod}.yaml"]["spec"]["egress"].append(rule)

    with pytest.raises(ManifestError, match=f"{pod}: has egress"):
        check_pods(task, pod_facts(task, tampered(kind, add), CONFIG))
