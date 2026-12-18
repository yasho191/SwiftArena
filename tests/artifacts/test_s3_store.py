from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any

import pytest
from botocore.stub import ANY, Stubber
from emulator import unique

from swiftarena.artifacts import ArtifactRef, ArtifactStore, S3ArtifactStore
from swiftarena.artifacts.base import DEFAULT_MAX_BYTES
from swiftarena.artifacts.testing import KEY, ArtifactStoreContract, MakeStore, chunks, collect
from swiftarena.aws import AwsClients, AwsConfig
from swiftarena.components import build
from swiftarena.errors import ArtifactError, ArtifactExistsError, MissingArtifactError
from swiftarena.records import Digest

OFFLINE = AwsConfig(region="us-east-1")


@pytest.mark.emulator
class TestS3ArtifactStore(ArtifactStoreContract):
    @pytest.fixture
    def connector(self, aws: AwsClients) -> MakeStore:
        def make(*, max_bytes: int = DEFAULT_MAX_BYTES) -> ArtifactStore:
            bucket = unique("swiftarena")
            aws.s3.create_bucket(Bucket=bucket)
            return S3ArtifactStore(bucket, aws=aws.config, max_bytes=max_bytes, clients=aws)

        return make

    @pytest.fixture
    def corrupt(self, aws: AwsClients) -> object:
        def replace(store: ArtifactStore, key: str, data: bytes) -> None:
            assert isinstance(store, S3ArtifactStore)
            aws.s3.put_object(Bucket=store.bucket, Key=key, Body=data)

        return replace

    async def test_a_listing_pages_past_a_thousand_keys(self, connector: MakeStore) -> None:
        store = connector()
        for n in range(1_005):
            await store.create(KEY.evidence(f"part-{n:04}.jsonl"), chunks(b"{}"))

        keys = [key async for key in store.keys("evaluators/")]

        assert len(keys) == 1_005
        assert keys == sorted(keys)


@pytest.fixture
def stubbed() -> Iterator[tuple[S3ArtifactStore, Stubber]]:
    """A store whose S3 client answers from a script; nothing leaves the process."""
    clients = AwsClients(OFFLINE)
    with Stubber(clients.s3) as stub:
        yield S3ArtifactStore("swiftarena", aws=OFFLINE, clients=clients), stub
        stub.assert_no_pending_responses()


def refuse(stub: Stubber, code: str, status: int) -> None:
    stub.add_client_error(
        "put_object", code, http_status_code=status, expected_params=put(KEY.report())
    )


def put(key: str) -> dict[str, Any]:
    return {"Bucket": "swiftarena", "Key": key, "Body": ANY, "ContentLength": 2, "IfNoneMatch": "*"}


async def test_a_conditional_write_in_flight_is_retried_until_s3_decides(
    stubbed: tuple[S3ArtifactStore, Stubber],
) -> None:
    store, stub = stubbed
    stub.add_client_error(
        "put_object",
        "ConditionalRequestConflict",
        http_status_code=409,
        expected_params=put(KEY.report()),
    )
    stub.add_client_error(
        "put_object", "PreconditionFailed", http_status_code=412, expected_params=put(KEY.report())
    )

    with pytest.raises(ArtifactExistsError):
        await store.create(KEY.report(), chunks(b"{}"))


async def test_a_conflict_that_never_settles_is_an_error(
    stubbed: tuple[S3ArtifactStore, Stubber],
) -> None:
    store, stub = stubbed
    for _ in range(5):
        stub.add_client_error(
            "put_object",
            "ConditionalRequestConflict",
            http_status_code=409,
            expected_params=put(KEY.report()),
        )

    with pytest.raises(ArtifactError, match="ConditionalRequestConflict"):
        await store.create(KEY.report(), chunks(b"{}"))


REF = ArtifactRef(
    digest=Digest("sha256:" + "0" * 64), size=2, media_type="text/plain", audience="campaign"
)
CALLS: dict[str, Callable[[S3ArtifactStore], Awaitable[object]]] = {
    "put_object": lambda store: store.create(KEY.report(), chunks(b"{}")),
    "get_object": lambda store: collect(store.read(KEY.report())),
    "head_object": lambda store: store.exists(REF),
    "list_objects_v2": lambda store: collect_keys(store.keys("campaigns/")),
}


async def collect_keys(keys: AsyncIterator[str]) -> list[str]:
    return [key async for key in keys]


@pytest.mark.parametrize("operation", sorted(CALLS))
async def test_a_refusal_from_s3_is_an_error_not_an_absence(
    stubbed: tuple[S3ArtifactStore, Stubber], operation: str
) -> None:
    store, stub = stubbed
    stub.add_client_error(operation, "AccessDenied", http_status_code=403)

    with pytest.raises(ArtifactError, match="AccessDenied"):
        await CALLS[operation](store)


async def test_a_missing_object_is_missing(stubbed: tuple[S3ArtifactStore, Stubber]) -> None:
    store, stub = stubbed
    stub.add_client_error("head_object", "404", http_status_code=404)
    stub.add_client_error("get_object", "NoSuchKey", http_status_code=404)

    assert not await store.exists(REF)
    with pytest.raises(MissingArtifactError):
        await collect(store.read(KEY.report()))


def test_the_spec_names_the_bucket_and_the_aws_config_and_no_credential() -> None:
    store = S3ArtifactStore("swiftarena", aws={"region": "eu-west-1", "profile": "dev"})

    spec = store.spec()
    rebuilt = build(spec, registry_only=True)

    assert spec.type == "s3_artifact_store"
    assert spec.params["aws"] == {
        "region": "eu-west-1",
        "profile": "dev",
        "endpoint_url": None,
        "max_attempts": 5,
        "connect_timeout_s": 5.0,
        "read_timeout_s": 60.0,
    }
    assert isinstance(rebuilt, S3ArtifactStore)
    assert (rebuilt.bucket, rebuilt.aws) == ("swiftarena", store.aws)
