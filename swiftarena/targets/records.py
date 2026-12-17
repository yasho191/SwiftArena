"""What candidates run on: the hardware, and the baseline engine on it."""

import re
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    PositiveInt,
    model_validator,
)

from swiftarena.records import PinnedImageField, Record, TargetName

AcceleratorType = Literal[
    "A10G", "L4", "L40S", "A100", "H100", "H200", "B200", "Trainium", "Trainium2", "Inferentia2"
]


# The accelerator types a campaign may name, by maker; a new type is one entry here.
_MAKERS: dict[str, Literal["nvidia", "neuron"]] = {
    "A10G": "nvidia",
    "L4": "nvidia",
    "L40S": "nvidia",
    "A100": "nvidia",
    "H100": "nvidia",
    "H200": "nvidia",
    "B200": "nvidia",
    "Trainium": "neuron",
    "Trainium2": "neuron",
    "Inferentia2": "neuron",
}


_FAMILIES: dict[str, Literal["nvidia", "neuron"]] = {
    "p": "nvidia",
    "g": "nvidia",
    "trn": "neuron",
    "inf": "neuron",
}


_INSTANCE = re.compile(r"(?P<family>[a-z]+)\d+[a-z0-9-]*\.[a-z0-9]+")


class Hardware(Record):
    """What a campaign's candidates run on: an accelerator type, the EC2 instance type that
    carries it, and how many accelerators one engine uses; every candidate uses the same.

    `usd_per_hour` is what those accelerators cost: the instance's price times
    `accelerators` over the instance's total. It turns capacity into the cost per 1M output
    tokens that ranks the leaderboard.
    """

    accelerator: AcceleratorType
    instance: Annotated[str, Field(examples=["p5.48xlarge", "trn2.48xlarge"])]
    accelerators: PositiveInt = 1
    usd_per_hour: Annotated[Decimal, Field(gt=0, decimal_places=6)]

    @property
    def kind(self) -> Literal["nvidia", "neuron"]:
        """The accelerator's maker."""
        return _MAKERS[self.accelerator]

    @property
    def label(self) -> TargetName:
        """How reports and the leaderboard name this hardware: the accelerator, lowercase."""
        return TargetName(self.accelerator.lower())

    @model_validator(mode="after")
    def _instance_carries_it(self) -> Self:
        match = _INSTANCE.fullmatch(self.instance)
        if match is None or match["family"] not in _FAMILIES:
            raise ValueError(
                f"instance: {self.instance!r} is not an EC2 GPU or Trainium instance type, "
                "such as p5.48xlarge"
            )
        if _FAMILIES[match["family"]] != self.kind:
            raise ValueError(
                f"instance: a {self.instance} doesn't carry {self.accelerator} accelerators"
            )
        return self


class Engine(Record):
    """The pinned baseline engine, run with its own defaults: no campaign sets its flags.

    `image` is pinned by digest, from any registry, such as Docker Hub or ECR. The engine's
    source commit is read from the image when the baseline is measured, and recorded with it.
    Candidates change flags; the baseline they're measured against is the engine as released,
    so a win can't come from a baseline configured to lose.
    """

    kind: Literal["vllm", "vllm-neuron"]
    image: PinnedImageField
