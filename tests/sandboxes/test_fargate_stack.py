"""The stack template: the YAML in the repository is what the code renders, and keeps the rules."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from swiftarena.sandboxes.fargate import container_definitions
from swiftarena.sandboxes.fargate_stack import render, template
from swiftarena.testing.contracts.sandbox import PYTHON_IMAGE

ROOT = Path(__file__).parent.parent.parent
TEMPLATE = template()
RESOURCES: dict[str, Any] = TEMPLATE["Resources"]
ROUTES_OUT = {
    "AWS::EC2::EgressOnlyInternetGateway",
    "AWS::EC2::InternetGateway",
    "AWS::EC2::NatGateway",
    "AWS::EC2::Route",
    "AWS::EC2::TransitGatewayAttachment",
    "AWS::EC2::VPCGatewayAttachment",
    "AWS::EC2::VPCPeeringConnection",
    "AWS::EC2::VPNGateway",
}
# Actions that IAM can't scope to a resource, each of which the stack allows on "*".
UNSCOPED = {"ecr:GetAuthorizationToken", "ecs:DescribeTaskDefinition", "ecs:ListTasks"}


def walk(value: Any) -> Iterator[Any]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def of_type(kind: str) -> dict[str, dict[str, Any]]:
    return {name: r["Properties"] for name, r in RESOURCES.items() if r["Type"] == kind}


def statements(policy: dict[str, Any]) -> list[dict[str, Any]]:
    return list(policy["Statement"])


def actions(statement: dict[str, Any]) -> set[str]:
    action = statement["Action"]
    return {action} if isinstance(action, str) else set(action)


def iam_statements() -> list[dict[str, Any]]:
    found = []
    for properties in [
        *of_type("AWS::IAM::Role").values(),
        *of_type("AWS::IAM::ManagedPolicy").values(),
    ]:
        documents = [p["PolicyDocument"] for p in properties.get("Policies", [])]
        documents += [properties["PolicyDocument"]] if "PolicyDocument" in properties else []
        found += [s for document in documents for s in statements(document)]
    return found


def test_the_committed_template_is_what_the_code_renders() -> None:
    committed = (ROOT / "infra" / "aws" / "fargate-sandbox.yaml").read_text(encoding="utf-8")

    assert committed == render(), "run `python scripts/render_golden.py` and review the diff"
    assert yaml.safe_load(committed) == TEMPLATE


def test_the_default_image_is_the_one_the_sandbox_contract_runs() -> None:
    assert TEMPLATE["Parameters"]["ImageDigest"]["Default"] == PYTHON_IMAGE.rpartition("@")[2]


def test_nothing_routes_out_of_the_vpc_or_opens_to_every_address() -> None:
    assert {r["Type"] for r in RESOURCES.values()} & ROUTES_OUT == set()
    assert {"0.0.0.0/0", "::/0"} & {v for v in walk(TEMPLATE) if isinstance(v, str)} == set()
    [subnet] = of_type("AWS::EC2::Subnet").values()
    assert subnet["MapPublicIpOnLaunch"] is False
    assert "Ipv6CidrBlock" not in subnet


def test_tasks_accept_nothing_and_reach_only_the_endpoints_and_the_s3_prefix_list() -> None:
    tasks = RESOURCES["TaskSecurityGroup"]["Properties"]
    egress = [*tasks["SecurityGroupEgress"], RESOURCES["TaskToEndpoints"]["Properties"]]
    endpoints = RESOURCES["EndpointSecurityGroup"]["Properties"]

    assert "SecurityGroupIngress" not in tasks
    assert of_type("AWS::EC2::SecurityGroupIngress") == {}
    assert [(e["IpProtocol"], e["FromPort"], e["ToPort"]) for e in egress] == [
        ("tcp", 443, 443)
    ] * 2
    assert [
        e.get("DestinationPrefixListId") or e["DestinationSecurityGroupId"] for e in egress
    ] == [
        {"Ref": "S3PrefixListId"},
        {"Fn::GetAtt": ["EndpointSecurityGroup", "GroupId"]},
    ]
    assert [i["SourceSecurityGroupId"] for i in endpoints["SecurityGroupIngress"]] == [
        {"Fn::GetAtt": ["TaskSecurityGroup", "GroupId"]}
    ]
    assert [e["CidrIp"] for e in endpoints["SecurityGroupEgress"]] == ["127.0.0.1/32"]


def test_each_endpoint_admits_only_what_image_pulls_and_log_delivery_need() -> None:
    endpoints = of_type("AWS::EC2::VPCEndpoint")
    execution_role = {"ArnEquals": {"aws:PrincipalArn": {"Fn::GetAtt": ["ExecutionRole", "Arn"]}}}

    assert {e["ServiceName"]["Fn::Sub"].rpartition("}.")[2] for e in endpoints.values()} == {
        "ecr.api",
        "ecr.dkr",
        "logs",
        "s3",
    }
    for name, endpoint in endpoints.items():
        for statement in statements(endpoint["PolicyDocument"]):
            if endpoint["VpcEndpointType"] == "Interface":
                assert statement["Condition"] == execution_role, name
            else:
                assert actions(statement) == {"s3:GetObject"}
                assert "starport-layer-bucket" in statement["Resource"]["Fn::Sub"]


def test_dns_answers_amazonaws_names_and_nothing_else() -> None:
    rules = RESOURCES["DnsFirewall"]["Properties"]["FirewallRules"]
    domains = {
        name: p["Domains"]
        for name, p in of_type("AWS::Route53Resolver::FirewallDomainList").items()
    }

    assert [
        (r["Priority"], domains[r["FirewallDomainListId"]["Fn::GetAtt"][0]], r["Action"])
        for r in rules
    ] == [
        (1, ["amazonaws.com", "*.amazonaws.com"], "ALLOW"),
        (2, ["*"], "BLOCK"),
    ]
    assert rules[1]["BlockResponse"] == "NXDOMAIN"
    association = RESOURCES["DnsFirewallAssociation"]["Properties"]
    assert association["VpcId"] == {"Ref": "Vpc"}


def test_the_task_has_no_role_and_runs_the_containers_the_sandbox_checks_for() -> None:
    task = RESOURCES["TaskDefinition"]["Properties"]
    rendered = yaml.safe_load(render())["Resources"]["TaskDefinition"]["Properties"]

    assert "TaskRoleArn" not in task
    assert [c["Name"] for c in rendered["ContainerDefinitions"]] == [
        c["name"] for c in container_definitions("", "", "")
    ]
    job = rendered["ContainerDefinitions"][1]
    assert (job["User"], job["ReadonlyRootFilesystem"], job["LinuxParameters"]["Capabilities"]) == (
        "65534:65534",
        True,
        {"Drop": ["ALL"]},
    )
    assert {m["ContainerPath"]: m["ReadOnly"] for m in job["MountPoints"]}["/swiftarena"] is True
    assert "LogConfiguration" not in job


def test_no_policy_passes_a_role_registers_a_task_or_allows_every_action() -> None:
    granted = set().union(*(actions(s) for s in iam_statements()))

    assert {"iam:PassRole", "ecs:RegisterTaskDefinition", "ecs:ExecuteCommand"} & granted == set()
    assert not any("*" in action for action in granted)
    assert all(s["Effect"] == "Allow" for s in iam_statements())


def test_only_actions_iam_cannot_scope_are_allowed_on_every_resource() -> None:
    unscoped = set().union(
        *(actions(s) for s in iam_statements() if s.get("Resource") == "*" and "Principal" not in s)
    )

    assert unscoped <= UNSCOPED


@pytest.mark.parametrize(
    "action", ["ecs:RunTask", "ecs:StopTask", "ecs:DescribeTasks", "ecs:ListTasks"]
)
def test_the_caller_runs_and_stops_tasks_only_in_the_stack_cluster(action: str) -> None:
    caller = RESOURCES["CallerPolicy"]["Properties"]["PolicyDocument"]
    [statement] = [s for s in statements(caller) if action in actions(s)]

    assert statement["Condition"] == {
        "ArnEquals": {"ecs:cluster": {"Fn::GetAtt": ["Cluster", "Arn"]}}
    }


def test_github_assumes_its_role_only_for_main_and_pull_requests_of_one_repository() -> None:
    [trust] = statements(RESOURCES["GitHubRole"]["Properties"]["AssumeRolePolicyDocument"])

    assert trust["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert trust["Condition"] == {
        "StringEquals": {
            "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
            "token.actions.githubusercontent.com:sub": [
                {"Fn::Sub": "repo:${GitHubRepository}:ref:refs/heads/main"},
                {"Fn::Sub": "repo:${GitHubRepository}:pull_request"},
            ],
        }
    }
