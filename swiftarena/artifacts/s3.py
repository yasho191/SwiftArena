"""The artifact store in an S3 bucket: the collab space's tree, with create-only writes."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from tempfile import SpooledTemporaryFile
from typing import Any

from botocore.exceptions import ClientError

from swiftarena.artifacts.base import CHUNK_BYTES, DEFAULT_MAX_BYTES, ArtifactStore
from swiftarena.aws.clients import AwsClients, iterate_in_thread
from swiftarena.aws.records import AwsConfig
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.errors import ArtifactError, MissingArtifactError

_SPOOL_BYTES = 8 * 1024 * 1024
# S3 answers 409 ConditionalRequestConflict while another conditional write to the key is in
# flight, and asks the caller to retry; the retry then sees the winner's object as a 412.
_CONFLICT_ATTEMPTS = 5
_CONFLICT_DELAY_S = 0.05


class S3ArtifactStore(ArtifactStore):
    """An artifact store in one S3 bucket, under the keys the file store uses on disk.

    Every write is a PutObject with `If-None-Match: *`, so S3 itself refuses a second write of
    a key, and of two concurrent writes exactly one wins. The bucket's own policy encrypts the
    objects and keeps them private; the store sets neither.
    """

    def __init__(
        self,
        bucket: str,
        *,
        aws: AwsConfig | Mapping[str, Any],
        max_bytes: int = DEFAULT_MAX_BYTES,
        clients: AwsClients | None = None,
    ) -> None:
        super().__init__(max_bytes=max_bytes)
        self.bucket = bucket
        self.aws = aws if isinstance(aws, AwsConfig) else AwsConfig.model_validate(aws)
        self._clients = clients or AwsClients(self.aws)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            bucket=self.bucket,
            aws=self.aws.model_dump(mode="json"),
            max_bytes=self.max_bytes,
        )

    async def _put(self, key: str, data: AsyncIterator[bytes]) -> bool:
        with SpooledTemporaryFile(max_size=_SPOOL_BYTES) as body:
            async for chunk in data:
                body.write(chunk)
            size = body.tell()
            for attempt in range(1, _CONFLICT_ATTEMPTS + 1):
                body.seek(0)
                try:
                    await asyncio.to_thread(
                        self._clients.s3.put_object,
                        Bucket=self.bucket,
                        Key=key,
                        Body=body,
                        ContentLength=size,
                        IfNoneMatch="*",
                    )
                    return True
                except ClientError as error:
                    if _status(error) == 412:
                        return False
                    if (
                        _code(error) != "ConditionalRequestConflict"
                        or attempt == _CONFLICT_ATTEMPTS
                    ):
                        raise _failed("PutObject", key, error) from error
                await asyncio.sleep(_CONFLICT_DELAY_S * attempt)
        raise AssertionError("unreachable: the last attempt returns or raises")

    async def _get(self, key: str) -> AsyncIterator[bytes]:
        try:
            response = await asyncio.to_thread(
                self._clients.s3.get_object, Bucket=self.bucket, Key=key
            )
        except ClientError as error:
            if _status(error) == 404:
                raise MissingArtifactError(f"no object under {key}") from None
            raise _failed("GetObject", key, error) from error
        body = response["Body"]
        try:
            async for chunk in iterate_in_thread(body.iter_chunks(CHUNK_BYTES)):
                yield chunk
        finally:
            body.close()

    async def _head(self, key: str) -> int | None:
        try:
            response = await asyncio.to_thread(
                self._clients.s3.head_object, Bucket=self.bucket, Key=key
            )
        except ClientError as error:
            if _status(error) == 404:
                return None
            raise _failed("HeadObject", key, error) from error
        return response["ContentLength"]

    async def _list(self, prefix: str) -> AsyncIterator[str]:
        pages = self._clients.s3.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=prefix
        )
        try:
            async for page in iterate_in_thread(pages):
                for item in page.get("Contents", []):
                    yield item["Key"]
        except ClientError as error:
            raise _failed("ListObjectsV2", prefix, error) from error


def _status(error: ClientError) -> int | None:
    return error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _failed(operation: str, key: str, error: ClientError) -> ArtifactError:
    return ArtifactError(f"S3 {operation} on {key} failed: {_code(error) or _status(error)}")
