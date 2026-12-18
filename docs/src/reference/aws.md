# AWS clients

The control plane's clients for S3, DynamoDB, SQS, and Bedrock Runtime: boto3's,
which AWS supports, made once from one `AwsConfig` and shared. Every client
follows the same policy: standard retries, connect and read timeouts, and a
`swiftarena-<version>` user agent.

Credentials come only from boto3's default chain: EKS Pod Identity in the
cluster, an SSO profile on a workstation. `AwsConfig` has no field for a key,
and refuses one. `endpoint_url` points every client at an emulator, such as
AWS Emulator in the tests.

The tests marked `emulator` run the clients against
[AWS Emulator](https://github.com/aws/aws-emulator), AWS's local emulator of its
APIs, which checks every request's signature as AWS does and emulates Bedrock
Runtime too. `infra/images/aws-emulator.Dockerfile` pins one version and installs
it only after checking AWS's signature, the signing key's fingerprint, and the
package's digest. The tests run it with telemetry off, its port published on
loopback only, and sign with the throwaway credentials it writes.

boto3 blocks, so async code calls a client through `asyncio.to_thread`, and
reads a streamed response, such as Bedrock's, with `iterate_in_thread`:

```pyi
reply = await asyncio.to_thread(clients.bedrock.converse, modelId=model, messages=messages)
stream = await asyncio.to_thread(clients.bedrock.converse_stream, modelId=model, messages=messages)
async for event in iterate_in_thread(stream["stream"]):
    ...
```

::: swiftarena.aws.records

::: swiftarena.aws.clients
