import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ProfileNotFound
from botocore.stub import Stubber
from pydantic import ValidationError

from swiftarena import __version__
from swiftarena.aws import AwsClients, AwsConfig, iterate_in_thread


@pytest.fixture(autouse=True)
def no_real_aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every test signs with throwaway keys and reads no profile, so none reaches real AWS.

    The tests that call the services themselves are in test_emulator.py."""
    empty = tmp_path / "empty"
    empty.write_text("")
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(empty))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(empty))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


@pytest.mark.parametrize(
    "fields",
    [
        {"region": "US East"},
        {"region": "us-east-1", "aws_access_key_id": "AKIA0000000000000000"},
        {"region": "us-east-1", "endpoint_url": "localhost:5000"},
        {"region": "us-east-1", "max_attempts": 0},
    ],
    ids=["region", "no-key-field", "endpoint-scheme", "attempts"],
)
def test_a_bad_config_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AwsConfig.model_validate(fields)


def test_every_client_follows_one_policy() -> None:
    config = AwsConfig(region="eu-west-1", max_attempts=3, connect_timeout_s=2, read_timeout_s=9)

    with AwsClients(config) as clients:
        made = [clients.s3, clients.dynamodb, clients.sqs, clients.bedrock]

    for client in made:
        policy: Any = client.meta.config  # botocore-stubs lacks user_agent_appid
        assert client.meta.region_name == "eu-west-1"
        assert policy.retries == {"mode": "standard", "total_max_attempts": 3}
        assert (policy.connect_timeout, policy.read_timeout) == (2, 9)
        assert policy.user_agent_appid == f"swiftarena-{__version__}"


@pytest.mark.parametrize(("endpoint", "style"), [(None, None), ("http://127.0.0.1:5000", "path")])
def test_s3_names_the_bucket_in_the_path_only_on_an_emulator(
    endpoint: str | None, style: str | None
) -> None:
    clients = AwsClients(AwsConfig(region="us-east-1", endpoint_url=endpoint))

    policy: Any = clients.s3.meta.config  # botocore-stubs lacks the s3 options
    assert (policy.s3 or {}).get("addressing_style") == style
    assert clients.s3.meta.endpoint_url == (endpoint or "https://s3.us-east-1.amazonaws.com")


def test_each_client_is_made_once_on_first_use(monkeypatch: pytest.MonkeyPatch) -> None:
    session = boto3.Session(region_name="us-east-1")
    made: list[str] = []
    real = session.client

    def counting(service: str, **kwargs: Any) -> Any:
        made.append(service)
        return real(service, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(session, "client", counting)
    clients = AwsClients(AwsConfig(region="us-east-1"), session=session)

    assert made == []
    threads = [threading.Thread(target=lambda: clients.dynamodb) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert clients.dynamodb is clients.dynamodb
    assert made == ["dynamodb"]


def test_close_releases_every_client_and_a_later_use_makes_a_new_one() -> None:
    clients = AwsClients(AwsConfig(region="us-east-1"))
    first = clients.sqs

    clients.close()

    assert clients.sqs is not first


def test_a_profile_comes_from_the_aws_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config_file = tmp_path / "config"
    config_file.write_text("[profile swiftarena-dev]\nregion = us-west-2\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))

    clients = AwsClients(AwsConfig(region="us-east-1", profile="swiftarena-dev"))

    assert clients.sqs.meta.region_name == "us-east-1"
    assert clients._session is not None
    assert clients._session.profile_name == "swiftarena-dev"


def test_a_missing_profile_fails_on_first_use_not_when_the_clients_are_made() -> None:
    clients = AwsClients(AwsConfig(region="us-east-1", profile="nowhere"))

    with pytest.raises(ProfileNotFound):
        clients.client("s3")


async def test_bedrock_calls_go_through_the_shared_client() -> None:
    clients = AwsClients(AwsConfig(region="us-east-1"))
    with Stubber(clients.bedrock) as stub:
        stub.add_response(
            "converse",
            {
                "output": {"message": {"role": "assistant", "content": [{"text": "4"}]}},
                "stopReason": "end_turn",
                "usage": {"inputTokens": 9, "outputTokens": 1, "totalTokens": 10},
                "metrics": {"latencyMs": 1},
            },
            {"modelId": "m", "messages": [{"role": "user", "content": [{"text": "2 + 2?"}]}]},
        )

        reply = await asyncio.to_thread(
            clients.bedrock.converse,
            modelId="m",
            messages=[{"role": "user", "content": [{"text": "2 + 2?"}]}],
        )

    assert reply["output"]["message"]["content"][0]["text"] == "4"
    assert reply["usage"]["outputTokens"] == 1


async def test_a_blocking_stream_is_read_without_blocking_the_loop() -> None:
    gate = threading.Event()

    def stream() -> Iterator[int]:
        yield 1
        gate.wait(timeout=5)
        yield 2

    seen: list[int] = []

    async def read() -> None:
        async for item in iterate_in_thread(stream()):
            seen.append(item)

    reading = asyncio.create_task(read())
    while seen != [1]:
        await asyncio.sleep(0)
    gate.set()
    await asyncio.wait_for(reading, timeout=5)

    assert seen == [1, 2]


async def test_a_stream_error_reaches_the_reader() -> None:
    def stream() -> Iterator[int]:
        yield 1
        raise ConnectionError("stream reset")

    with pytest.raises(ConnectionError, match="stream reset"):
        async for _ in iterate_in_thread(stream()):
            pass
