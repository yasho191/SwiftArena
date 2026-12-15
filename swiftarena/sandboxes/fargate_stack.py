"""The CloudFormation stack `FargateSandbox` runs on, rendered to infra/aws/fargate-sandbox.yaml.

Run `python scripts/render_golden.py` after changing it, then review the template's diff.
"""

from typing import Any

from swiftarena.sandboxes.fargate import container_definitions

# The digest of the image the sandbox contract runs, python:3.12-slim.
DEFAULT_IMAGE_DIGEST = "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
GITHUB_OIDC = "token.actions.githubusercontent.com"
# GitHub's published thumbprints; IAM now trusts GitHub's certificate authority without them.
GITHUB_THUMBPRINTS = (
    "6938fd4d98bab03faadb97b34396831e3780aea1",
    "1c58a3a8518e8759bf075b76b750d4f2df264fcd",
)
HEADER = """\
# The AWS stack FargateSandbox runs jobs on. Rendered from swiftarena/sandboxes/fargate_stack.py by
# scripts/render_golden.py; edit that file, not this one. Deploy it with your own credentials:
# see "Setting up AWS" under FargateSandbox in docs/src/design.md.
"""
VERSION = "2012-10-17"


def template() -> dict[str, Any]:
    """The stack: a VPC with no route out, the endpoints image pulls and logs need, and the task."""
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": (
            "SwiftArena FargateSandbox: one task per job, no task role, and a subnet whose only "
            "reachable addresses are the ECR, S3, and CloudWatch Logs endpoints."
        ),
        "Parameters": _parameters(),
        "Conditions": {
            "HasGitHubRepository": {"Fn::Not": [{"Fn::Equals": [_ref("GitHubRepository"), ""]}]},
            "CreatesGitHubOidcProvider": {"Fn::Equals": [_ref("CreateGitHubOidcProvider"), "true"]},
        },
        "Resources": {
            **_network(),
            **_endpoints(),
            **_dns_firewall(),
            **_task(),
            **_caller(),
            **_github(),
        },
        "Outputs": _outputs(),
    }


def render() -> str:
    """The template as YAML, with each multi-line string as a literal block a reviewer can read."""
    import yaml

    class Dumper(yaml.SafeDumper):
        def ignore_aliases(self, data: object) -> bool:
            return True  # CloudFormation reads plain YAML, without anchors.

    def string(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
        style = "|" if "\n" in value else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)

    Dumper.add_representer(str, string)
    return HEADER + yaml.dump(template(), Dumper=Dumper, sort_keys=False, width=100)


def _parameters() -> dict[str, Any]:
    return {
        "ImageDigest": {
            "Type": "String",
            "Default": DEFAULT_IMAGE_DIGEST,
            "AllowedPattern": "^sha256:[0-9a-f]{64}$",
            "Description": (
                "Digest of the one image the stack runs. Copy that image into the stack's "
                "repository before you run a job."
            ),
        },
        "RepositoryName": {
            "Type": "String",
            "Default": "swiftarena-sandbox",
            "AllowedPattern": "^[a-z0-9][a-z0-9._/-]*$",
            "Description": "Name of the ECR repository the stack creates for its image.",
        },
        "S3PrefixListId": {
            "Type": "String",
            "AllowedPattern": "^pl-[0-9a-f]+$",
            "Description": (
                "ID of the region's com.amazonaws.<region>.s3 prefix list, the addresses through "
                "which tasks fetch image layers."
            ),
        },
        "GitHubRepository": {
            "Type": "String",
            "Default": "",
            "AllowedPattern": "^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?$",
            "Description": (
                "owner/name of the GitHub repository whose workflows may run jobs here. "
                "Empty creates no role for GitHub."
            ),
        },
        "CreateGitHubOidcProvider": {
            "Type": "String",
            "Default": "false",
            "AllowedValues": ["true", "false"],
            "Description": (
                "true creates the account's GitHub OIDC provider. Leave false if the account "
                "already has one."
            ),
        },
    }


def _network() -> dict[str, Any]:
    https = {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443}
    return {
        "Vpc": {
            "Type": "AWS::EC2::VPC",
            "Properties": {
                "CidrBlock": "10.86.0.0/16",
                "EnableDnsSupport": True,
                "EnableDnsHostnames": True,
                "Tags": [{"Key": "Name", "Value": _sub("${AWS::StackName}")}],
            },
        },
        "Subnet": {
            "Type": "AWS::EC2::Subnet",
            "Properties": {
                "VpcId": _ref("Vpc"),
                "CidrBlock": "10.86.0.0/20",
                "AvailabilityZone": {"Fn::Select": [0, {"Fn::GetAZs": ""}]},
                "MapPublicIpOnLaunch": False,
                "Tags": [{"Key": "Name", "Value": _sub("${AWS::StackName}-tasks")}],
            },
        },
        # The subnet's only routes are the local one and the S3 gateway endpoint's. The VPC has
        # no internet gateway, NAT gateway, peering, or transit gateway to route anything else.
        "RouteTable": {"Type": "AWS::EC2::RouteTable", "Properties": {"VpcId": _ref("Vpc")}},
        "SubnetRouteTable": {
            "Type": "AWS::EC2::SubnetRouteTableAssociation",
            "Properties": {"SubnetId": _ref("Subnet"), "RouteTableId": _ref("RouteTable")},
        },
        "TaskSecurityGroup": {
            "Type": "AWS::EC2::SecurityGroup",
            "Properties": {
                "GroupDescription": (
                    "Sandbox tasks: no ingress; egress only to the stack endpoints and S3"
                ),
                "VpcId": _ref("Vpc"),
                "SecurityGroupEgress": [
                    {
                        **https,
                        "DestinationPrefixListId": _ref("S3PrefixListId"),
                        "Description": "Image layers from S3 through the gateway endpoint",
                    }
                ],
            },
        },
        "TaskToEndpoints": {
            "Type": "AWS::EC2::SecurityGroupEgress",
            "Properties": {
                **https,
                "GroupId": _get("TaskSecurityGroup", "GroupId"),
                "DestinationSecurityGroupId": _get("EndpointSecurityGroup", "GroupId"),
                "Description": "ECR and CloudWatch Logs through their interface endpoints",
            },
        },
        "EndpointSecurityGroup": {
            "Type": "AWS::EC2::SecurityGroup",
            "Properties": {
                "GroupDescription": "Interface endpoints: TCP 443 from sandbox tasks only",
                "VpcId": _ref("Vpc"),
                "SecurityGroupIngress": [
                    {
                        **https,
                        "SourceSecurityGroupId": _get("TaskSecurityGroup", "GroupId"),
                        "Description": "Sandbox tasks",
                    }
                ],
                "SecurityGroupEgress": [
                    {
                        "IpProtocol": "-1",
                        "CidrIp": "127.0.0.1/32",
                        "Description": "No egress; replaces the default rule that allows all",
                    }
                ],
            },
        },
    }


def _endpoints() -> dict[str, Any]:
    execution_role = {"ArnEquals": {"aws:PrincipalArn": _get("ExecutionRole", "Arn")}}
    ecr = _policy(
        {
            "Principal": "*",
            "Action": "ecr:GetAuthorizationToken",
            "Resource": "*",
            "Condition": execution_role,
        },
        {
            "Principal": "*",
            "Action": _ECR_PULL,
            "Resource": _get("Repository", "Arn"),
            "Condition": execution_role,
        },
    )
    logs = _policy(
        {
            "Principal": "*",
            "Action": _LOGS_WRITE,
            "Resource": _LOG_STREAMS,
            "Condition": execution_role,
        }
    )
    # ECR serves layers from this bucket through URLs it signs itself, so the principal is ECR's.
    layers = _policy(
        {
            "Principal": "*",
            "Action": "s3:GetObject",
            "Resource": _sub(
                "arn:${AWS::Partition}:s3:::prod-${AWS::Region}-starport-layer-bucket/*"
            ),
        }
    )

    def interface(service: str, policy: dict[str, Any]) -> dict[str, Any]:
        return {
            "Type": "AWS::EC2::VPCEndpoint",
            "Properties": {
                "VpcEndpointType": "Interface",
                "ServiceName": _sub(f"com.amazonaws.${{AWS::Region}}.{service}"),
                "VpcId": _ref("Vpc"),
                "SubnetIds": [_ref("Subnet")],
                "SecurityGroupIds": [_ref("EndpointSecurityGroup")],
                "PrivateDnsEnabled": True,
                "PolicyDocument": policy,
            },
        }

    return {
        "EcrApiEndpoint": interface("ecr.api", ecr),
        "EcrDockerEndpoint": interface("ecr.dkr", ecr),
        "LogsEndpoint": interface("logs", logs),
        "S3Endpoint": {
            "Type": "AWS::EC2::VPCEndpoint",
            "Properties": {
                "VpcEndpointType": "Gateway",
                "ServiceName": _sub("com.amazonaws.${AWS::Region}.s3"),
                "VpcId": _ref("Vpc"),
                "RouteTableIds": [_ref("RouteTable")],
                "PolicyDocument": layers,
            },
        },
    }


def _dns_firewall() -> dict[str, Any]:
    # The VPC's resolver would answer any name, and a query for a name the job made up carries
    # data to whoever runs that name's DNS. The firewall answers amazonaws.com names only.
    return {
        "AmazonDomains": {
            "Type": "AWS::Route53Resolver::FirewallDomainList",
            "Properties": {
                "Name": _sub("${AWS::StackName}-amazonaws"),
                "Domains": ["amazonaws.com", "*.amazonaws.com"],
            },
        },
        "AllDomains": {
            "Type": "AWS::Route53Resolver::FirewallDomainList",
            "Properties": {"Name": _sub("${AWS::StackName}-all"), "Domains": ["*"]},
        },
        "DnsFirewall": {
            "Type": "AWS::Route53Resolver::FirewallRuleGroup",
            "Properties": {
                "Name": _sub("${AWS::StackName}"),
                "FirewallRules": [
                    {
                        "Priority": 1,
                        "FirewallDomainListId": _get("AmazonDomains", "Id"),
                        "Action": "ALLOW",
                    },
                    {
                        "Priority": 2,
                        "FirewallDomainListId": _get("AllDomains", "Id"),
                        "Action": "BLOCK",
                        "BlockResponse": "NXDOMAIN",
                    },
                ],
            },
        },
        "DnsFirewallAssociation": {
            "Type": "AWS::Route53Resolver::FirewallRuleGroupAssociation",
            "Properties": {
                "Name": _sub("${AWS::StackName}"),
                "FirewallRuleGroupId": _get("DnsFirewall", "Id"),
                "VpcId": _ref("Vpc"),
                "Priority": 1000,
            },
        },
    }


def _task() -> dict[str, Any]:
    image = _sub("${Repository.RepositoryUri}@${ImageDigest}")
    containers = container_definitions(image, _ref("LogGroup"), _ref("AWS::Region"))
    return {
        "Cluster": {
            "Type": "AWS::ECS::Cluster",
            "Properties": {"ClusterSettings": [{"Name": "containerInsights", "Value": "disabled"}]},
        },
        "LogGroup": {
            "Type": "AWS::Logs::LogGroup",
            "Properties": {
                "LogGroupName": _sub("/swiftarena/${AWS::StackName}"),
                "RetentionInDays": 1,
            },
        },
        "Repository": {
            "Type": "AWS::ECR::Repository",
            "Properties": {
                "RepositoryName": _ref("RepositoryName"),
                "ImageTagMutability": "IMMUTABLE",
                "ImageScanningConfiguration": {"ScanOnPush": True},
            },
        },
        # Fargate's agent holds this role outside every container to pull the image and ship
        # the relay's log stream. The task definition has no task role, so no container holds one.
        "ExecutionRole": {
            "Type": "AWS::IAM::Role",
            "Properties": {
                "Description": "Pulls the sandbox image and ships the relay log stream",
                "AssumeRolePolicyDocument": _policy(
                    {
                        "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                        "Condition": {
                            "StringEquals": {"aws:SourceAccount": _ref("AWS::AccountId")},
                            "ArnLike": {
                                "aws:SourceArn": _sub(
                                    "arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:*"
                                )
                            },
                        },
                    }
                ),
                "Policies": [
                    {
                        "PolicyName": "pull-image-and-ship-logs",
                        "PolicyDocument": _policy(
                            {"Action": "ecr:GetAuthorizationToken", "Resource": "*"},
                            {"Action": _ECR_PULL, "Resource": _get("Repository", "Arn")},
                            {"Action": _LOGS_WRITE, "Resource": _LOG_STREAMS},
                        ),
                    }
                ],
            },
        },
        "TaskDefinition": {
            "Type": "AWS::ECS::TaskDefinition",
            "Properties": {
                "Family": _ref("AWS::StackName"),
                "RequiresCompatibilities": ["FARGATE"],
                "NetworkMode": "awsvpc",
                "Cpu": "256",
                "Memory": "512",
                "RuntimePlatform": {"CpuArchitecture": "X86_64", "OperatingSystemFamily": "LINUX"},
                "ExecutionRoleArn": _get("ExecutionRole", "Arn"),
                "Volumes": [{"Name": "workspace"}, {"Name": "scratch"}, {"Name": "io"}],
                "ContainerDefinitions": [_cloudformation(c) for c in containers],
            },
        },
    }


def _caller() -> dict[str, Any]:
    in_cluster = {"ArnEquals": {"ecs:cluster": _get("Cluster", "Arn")}}
    return {
        # Everything FargateSandbox calls, on this stack only. It has no iam:PassRole, so a
        # RunTask call can't add a task role through its overrides.
        "CallerPolicy": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": {
                "Description": "Run SwiftArena jobs on this stack, and nothing else",
                "PolicyDocument": _policy(
                    {"Action": "cloudformation:DescribeStacks", "Resource": _STACK},
                    {"Action": "ecs:DescribeTaskDefinition", "Resource": "*"},
                    {
                        "Action": "ecs:RunTask",
                        "Resource": _arn("ecs", "task-definition/${AWS::StackName}:*"),
                        "Condition": in_cluster,
                    },
                    {
                        "Action": ["ecs:DescribeTasks", "ecs:StopTask"],
                        "Resource": _arn("ecs", "task/${Cluster}/*"),
                        "Condition": in_cluster,
                    },
                    {"Action": "ecs:ListTasks", "Resource": "*", "Condition": in_cluster},
                    {"Action": "logs:GetLogEvents", "Resource": _LOG_STREAMS},
                ),
            },
        },
    }


def _github() -> dict[str, Any]:
    provider = _sub(f"arn:${{AWS::Partition}}:iam::${{AWS::AccountId}}:oidc-provider/{GITHUB_OIDC}")
    return {
        "GitHubOidcProvider": {
            "Type": "AWS::IAM::OIDCProvider",
            "Condition": "CreatesGitHubOidcProvider",
            "Properties": {
                "Url": f"https://{GITHUB_OIDC}",
                "ClientIdList": ["sts.amazonaws.com"],
                "ThumbprintList": list(GITHUB_THUMBPRINTS),
            },
        },
        # Live tests in GitHub Actions assume this role through OIDC, so no AWS key is stored.
        # Pushes to main and pull requests from branches of the repository may assume it.
        "GitHubRole": {
            "Type": "AWS::IAM::Role",
            "Condition": "HasGitHubRepository",
            "Properties": {
                "Description": "GitHub Actions runs FargateSandbox live tests on this stack",
                "MaxSessionDuration": 3600,
                "AssumeRolePolicyDocument": _policy(
                    {
                        "Principal": {
                            "Federated": {
                                "Fn::If": [
                                    "CreatesGitHubOidcProvider",
                                    _ref("GitHubOidcProvider"),
                                    provider,
                                ]
                            }
                        },
                        "Action": "sts:AssumeRoleWithWebIdentity",
                        "Condition": {
                            "StringEquals": {
                                f"{GITHUB_OIDC}:aud": "sts.amazonaws.com",
                                f"{GITHUB_OIDC}:sub": [
                                    _sub("repo:${GitHubRepository}:ref:refs/heads/main"),
                                    _sub("repo:${GitHubRepository}:pull_request"),
                                ],
                            }
                        },
                    }
                ),
                "ManagedPolicyArns": [_ref("CallerPolicy")],
                "Policies": [
                    {
                        "PolicyName": "copy-the-image-into-the-repository",
                        "PolicyDocument": _policy(
                            {"Action": "ecr:GetAuthorizationToken", "Resource": "*"},
                            {
                                "Action": [
                                    *_ECR_PULL,
                                    "ecr:CompleteLayerUpload",
                                    "ecr:DescribeImages",
                                    "ecr:InitiateLayerUpload",
                                    "ecr:PutImage",
                                    "ecr:UploadLayerPart",
                                ],
                                "Resource": _get("Repository", "Arn"),
                            },
                        ),
                    }
                ],
            },
        },
    }


def _outputs() -> dict[str, Any]:
    def output(description: str, value: object) -> dict[str, Any]:
        return {"Description": description, "Value": value}

    return {
        "Cluster": output("ECS cluster the tasks run in", _get("Cluster", "Arn")),
        "TaskDefinition": output("The task every session runs", _ref("TaskDefinition")),
        "Subnet": output("Subnet with no route out of the VPC", _ref("Subnet")),
        "SecurityGroup": output("Security group of every task", _ref("TaskSecurityGroup")),
        "LogGroup": output("Log group of the relay's output", _ref("LogGroup")),
        "Repository": output(
            "ECR repository of the stack's image", _get("Repository", "RepositoryUri")
        ),
        "ImageDigest": output("Digest of the one image the stack runs", _ref("ImageDigest")),
        "CallerPolicy": output("Managed policy for whoever runs jobs", _ref("CallerPolicy")),
        "GitHubRole": {
            "Condition": "HasGitHubRepository",
            **output("Role GitHub Actions assumes for live tests", _get("GitHubRole", "Arn")),
        },
    }


def _cloudformation(value: Any) -> Any:
    """An ECS API structure with CloudFormation's capitalized keys; log options keep theirs."""
    if isinstance(value, list):
        return [_cloudformation(item) for item in value]
    if isinstance(value, dict) and not any(key == "Ref" or key.startswith("Fn::") for key in value):
        return {
            key[0].upper() + key[1:]: item if key == "options" else _cloudformation(item)
            for key, item in value.items()
        }
    return value


def _policy(*statements: dict[str, Any]) -> dict[str, Any]:
    return {"Version": VERSION, "Statement": [{"Effect": "Allow", **s} for s in statements]}


def _arn(service: str, resource: str) -> dict[str, str]:
    return _sub(
        f"arn:${{AWS::Partition}}:{service}:${{AWS::Region}}:${{AWS::AccountId}}:{resource}"
    )


def _ref(name: str) -> dict[str, str]:
    return {"Ref": name}


def _get(resource: str, attribute: str) -> dict[str, list[str]]:
    return {"Fn::GetAtt": [resource, attribute]}


def _sub(text: str) -> dict[str, str]:
    return {"Fn::Sub": text}


_ECR_PULL = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
_LOGS_WRITE = ["logs:CreateLogStream", "logs:PutLogEvents"]
_LOG_STREAMS = _arn("logs", "log-group:${LogGroup}:log-stream:*")
_STACK = _arn("cloudformation", "stack/${AWS::StackName}/*")
