"""The AWS clients the control plane uses: S3, DynamoDB, SQS, and Bedrock Runtime.

They are boto3's, which AWS supports. boto3 blocks, so async code calls them through
`asyncio.to_thread`, and reads a streamed response with `iterate_in_thread`.
"""

import asyncio
import threading
from collections.abc import AsyncIterator, Iterable, Iterator
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, Self, TypeVar, cast

import boto3
from botocore.config import Config

from swiftarena._version import __version__
from swiftarena.aws.records import AwsConfig

if TYPE_CHECKING:
    from mypy_boto3_bedrock_runtime import BedrockRuntimeClient
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_sqs import SQSClient

Service = Literal["s3", "dynamodb", "sqs", "bedrock-runtime"]
T = TypeVar("T")
_DONE = object()


class AwsClients:
    """One client per service, made on first use from one `AwsConfig` and shared after.

    The boto3 session, and so the profile and credentials, are resolved on first use too, so
    making `AwsClients` needs no AWS configuration. boto3's clients are safe to share across
    threads; its sessions are not, so a lock guards the session while a client is made.
    """

    def __init__(self, config: AwsConfig, *, session: boto3.Session | None = None) -> None:
        self.config = config
        self._session = session
        self._lock = threading.Lock()
        self._clients: dict[Service, Any] = {}

    def botocore_config(self, service: Service) -> Config:
        """The retry, timeout, and identification policy every call to `service` follows."""
        return Config(
            region_name=self.config.region,
            retries={"mode": "standard", "total_max_attempts": self.config.max_attempts},
            connect_timeout=self.config.connect_timeout_s,
            read_timeout=self.config.read_timeout_s,
            # botocore takes `user_agent_appid` (1.31 and later); botocore-stubs lacks it.
            user_agent_appid=f"swiftarena-{__version__}",  # type: ignore[call-arg]
            # An emulator serves every bucket on one host, so S3 names the bucket in the path.
            s3={"addressing_style": "path"}
            if service == "s3" and self.config.endpoint_url
            else None,
        )

    def client(self, service: Service) -> Any:
        """The shared client for `service`, made on first use."""
        with self._lock:
            if self._session is None:
                self._session = boto3.Session(
                    profile_name=self.config.profile, region_name=self.config.region
                )
            if service not in self._clients:
                self._clients[service] = self._session.client(
                    service,
                    endpoint_url=self.config.endpoint_url,
                    config=self.botocore_config(service),
                )
            return self._clients[service]

    @property
    def s3(self) -> "S3Client":
        return cast("S3Client", self.client("s3"))

    @property
    def dynamodb(self) -> "DynamoDBClient":
        return cast("DynamoDBClient", self.client("dynamodb"))

    @property
    def sqs(self) -> "SQSClient":
        return cast("SQSClient", self.client("sqs"))

    @property
    def bedrock(self) -> "BedrockRuntimeClient":
        return cast("BedrockRuntimeClient", self.client("bedrock-runtime"))

    def close(self) -> None:
        """Close every client made so far, releasing its connection pool."""
        with self._lock:
            for made in self._clients.values():
                made.close()
            self._clients.clear()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


async def iterate_in_thread(items: Iterable[T]) -> AsyncIterator[T]:
    """Each item of a blocking iterable, such as a Bedrock response stream, read in a worker
    thread so the event loop keeps running between items."""
    iterator: Iterator[T] = iter(items)
    while True:
        item = await asyncio.to_thread(next, iterator, _DONE)
        if item is _DONE:
            return
        yield cast(T, item)
