"""How the control plane reaches AWS: one region, and the retry and timeout policy."""

from typing import Annotated

from pydantic import Field, PositiveFloat

from swiftarena.records import Record, TextField


class AwsConfig(Record):
    """Where and how the AWS clients connect. There is no field for a credential: the clients
    take theirs from the default chain, which is EKS Pod Identity in the cluster and an SSO
    profile on a workstation, so no long-lived key is ever configured here."""

    region: Annotated[str, Field(pattern=r"^[a-z]{2}(-[a-z]+)+-[0-9]+$")]
    profile: TextField | None = Field(
        default=None, description="A named profile, such as an SSO one; null for the default chain."
    )
    endpoint_url: Annotated[str, Field(pattern=r"^https?://[^\s/]+(/\S*)?$")] | None = Field(
        default=None,
        description="An emulator such as moto or DynamoDB Local; null for AWS itself.",
    )
    max_attempts: Annotated[int, Field(ge=1, le=10)] = Field(
        default=5, description="Attempts per call, the first included, under standard retries."
    )
    connect_timeout_s: PositiveFloat = 5.0
    read_timeout_s: PositiveFloat = 60.0
