"""The clients against AWS Emulator, AWS's local emulator of its APIs: `pytest -m emulator`.

The `emulator` and `aws` fixtures, in tests/conftest.py, start the pinned emulator and sign
with the throwaway credentials it writes.
"""

import asyncio

import httpx2
import pytest
from botocore.exceptions import ClientError
from emulator import Emulator, unique

from swiftarena.aws import AwsClients, iterate_in_thread

pytestmark = pytest.mark.emulator

MODEL = "anthropic.claude-3-haiku-20240307-v1:0"


async def test_s3_writes_are_create_only_and_uploads_go_through_presigned_urls(
    aws: AwsClients, emulator: Emulator
) -> None:
    bucket = unique("campaigns")
    await asyncio.to_thread(aws.s3.create_bucket, Bucket=bucket)
    await asyncio.to_thread(aws.s3.put_object, Bucket=bucket, Key="a", Body=b"1", IfNoneMatch="*")

    with pytest.raises(ClientError) as raised:
        await asyncio.to_thread(
            aws.s3.put_object, Bucket=bucket, Key="a", Body=b"2", IfNoneMatch="*"
        )
    url = aws.s3.generate_presigned_url(
        "put_object", Params={"Bucket": bucket, "Key": "b"}, ExpiresIn=60
    )
    async with httpx2.AsyncClient(verify=emulator.tls()) as http:
        uploaded = await http.put(url, content=b"report")
    stored = await asyncio.to_thread(aws.s3.get_object, Bucket=bucket, Key="b")

    assert raised.value.response["ResponseMetadata"]["HTTPStatusCode"] == 412
    assert uploaded.status_code == 200
    assert stored["Body"].read() == b"report"


async def test_s3_lists_by_prefix_and_tags_an_object(aws: AwsClients) -> None:
    bucket = unique("campaigns")
    await asyncio.to_thread(aws.s3.create_bucket, Bucket=bucket)
    for key in ("campaigns/c/results/r.json", "campaigns/c/notes.md", "evaluators/c/e.json"):
        await asyncio.to_thread(aws.s3.put_object, Bucket=bucket, Key=key, Body=b"x")

    listed = await asyncio.to_thread(aws.s3.list_objects_v2, Bucket=bucket, Prefix="campaigns/")
    await asyncio.to_thread(
        aws.s3.put_object_tagging,
        Bucket=bucket,
        Key="campaigns/c/results/r.json",
        Tagging={"TagSet": [{"Key": "stale", "Value": "true"}]},
    )
    tags = await asyncio.to_thread(
        aws.s3.get_object_tagging, Bucket=bucket, Key="campaigns/c/results/r.json"
    )

    assert sorted(item["Key"] for item in listed["Contents"]) == [
        "campaigns/c/notes.md",
        "campaigns/c/results/r.json",
    ]
    assert tags["TagSet"] == [{"Key": "stale", "Value": "true"}]


async def test_an_unsigned_request_is_refused(aws: AwsClients, emulator: Emulator) -> None:
    bucket = unique("campaigns")
    await asyncio.to_thread(aws.s3.create_bucket, Bucket=bucket)
    await asyncio.to_thread(aws.s3.put_object, Bucket=bucket, Key="a", Body=b"1")

    async with httpx2.AsyncClient(verify=emulator.tls()) as http:
        anonymous = await http.get(f"{emulator.endpoint}/{bucket}/a")

    assert anonymous.status_code == 403


async def test_dynamodb_creates_are_conditional_and_transactions_are_all_or_nothing(
    aws: AwsClients,
) -> None:
    table = unique("state")
    await asyncio.to_thread(
        aws.dynamodb.create_table,
        TableName=table,
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        BillingMode="PAY_PER_REQUEST",
    )
    await asyncio.to_thread(
        aws.dynamodb.get_waiter("table_exists").wait,
        TableName=table,
        WaiterConfig={"Delay": 1, "MaxAttempts": 60},
    )
    task = {"pk": {"S": "TASK#1"}}
    await asyncio.to_thread(
        aws.dynamodb.put_item,
        TableName=table,
        Item=task,
        ConditionExpression="attribute_not_exists(pk)",
    )

    with pytest.raises(aws.dynamodb.exceptions.ConditionalCheckFailedException):
        await asyncio.to_thread(
            aws.dynamodb.put_item,
            TableName=table,
            Item=task,
            ConditionExpression="attribute_not_exists(pk)",
        )
    with pytest.raises(aws.dynamodb.exceptions.TransactionCanceledException):
        await asyncio.to_thread(
            aws.dynamodb.transact_write_items,
            TransactItems=[
                {"Put": {"TableName": table, "Item": {"pk": {"S": "BUDGET#1"}}}},
                {
                    "Put": {
                        "TableName": table,
                        "Item": task,
                        "ConditionExpression": "attribute_not_exists(pk)",
                    }
                },
            ],
        )
    budget = await asyncio.to_thread(
        aws.dynamodb.get_item, TableName=table, Key={"pk": {"S": "BUDGET#1"}}
    )

    assert "Item" not in budget


async def test_dynamodb_refuses_a_transaction_of_more_than_100_actions(aws: AwsClients) -> None:
    table = unique("state")
    await asyncio.to_thread(
        aws.dynamodb.create_table,
        TableName=table,
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        BillingMode="PAY_PER_REQUEST",
    )
    await asyncio.to_thread(
        aws.dynamodb.get_waiter("table_exists").wait,
        TableName=table,
        WaiterConfig={"Delay": 1, "MaxAttempts": 60},
    )

    with pytest.raises(ClientError, match="ValidationException"):
        await asyncio.to_thread(
            aws.dynamodb.transact_write_items,
            TransactItems=[
                {"Put": {"TableName": table, "Item": {"pk": {"S": f"T#{n}"}}}} for n in range(101)
            ],
        )


async def test_sqs_delivers_a_message_until_it_is_deleted(aws: AwsClients) -> None:
    queue = (await asyncio.to_thread(aws.sqs.create_queue, QueueName=unique("reports")))["QueueUrl"]
    await asyncio.to_thread(aws.sqs.send_message, QueueUrl=queue, MessageBody="campaigns/x")

    received = await asyncio.to_thread(aws.sqs.receive_message, QueueUrl=queue, WaitTimeSeconds=1)
    (message,) = received["Messages"]
    await asyncio.to_thread(
        aws.sqs.delete_message, QueueUrl=queue, ReceiptHandle=message["ReceiptHandle"]
    )
    after = await asyncio.to_thread(aws.sqs.receive_message, QueueUrl=queue, WaitTimeSeconds=0)

    assert message["Body"] == "campaigns/x"
    assert "Messages" not in after


async def test_bedrock_answers_with_its_token_counts(aws: AwsClients) -> None:
    reply = await asyncio.to_thread(
        aws.bedrock.converse,
        modelId=MODEL,
        messages=[{"role": "user", "content": [{"text": "2 + 2?"}]}],
    )

    usage = reply["usage"]
    assert reply["output"]["message"]["role"] == "assistant"
    assert usage["inputTokens"] > 0 and usage["outputTokens"] > 0
    assert usage["totalTokens"] == usage["inputTokens"] + usage["outputTokens"]


async def test_a_bedrock_stream_is_read_event_by_event(aws: AwsClients) -> None:
    response = await asyncio.to_thread(
        aws.bedrock.converse_stream,
        modelId=MODEL,
        messages=[{"role": "user", "content": [{"text": "hello"}]}],
    )

    events = [event async for event in iterate_in_thread(response["stream"])]

    kinds = [next(iter(event)) for event in events]
    assert kinds[0] == "messageStart"
    assert "contentBlockDelta" in kinds
    assert kinds[-1] == "metadata"
    assert events[-1]["metadata"]["usage"]["outputTokens"] > 0
