"""Measure `label_dataset` throughput and peak memory against a scripted backend."""

import argparse
import json
import resource
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence

from pydantic import BaseModel

from swiftannotate.annotators import LLMAnnotator
from swiftannotate.labeler import Labeler
from swiftannotate.runner import label_dataset_sync
from swiftannotate.stores import RunDirectory
from swiftannotate.testing import ScriptedBackend
from swiftannotate.types import Message, Output, PromptResponse


class Verdict(BaseModel):
    verdict: str


class Grader(LLMAnnotator[PromptResponse, Verdict]):
    label_type = Verdict
    default_instructions = "Grade the response."

    def build_prompt(self, item: PromptResponse) -> list[Message]:
        return [*item.prompt, Message.user(item.response)]


class UnloggedBackend(ScriptedBackend):
    """A scripted backend that drops its call log, so memory measures the runner alone."""

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        reply = await super()._complete(messages, output_type)
        self.calls.clear()
        return reply


def items(count: int) -> Iterator[PromptResponse]:
    for n in range(count):
        yield PromptResponse(
            id=f"item-{n:08d}", prompt=[Message.user(f"Question {n}?")], response=f"Answer {n}."
        )


def peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 2**20 if sys.platform == "darwin" else peak / 2**10


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--items", type=int, default=10_000)
    parser.add_argument("--latency", type=float, default=0.1)
    parser.add_argument("--concurrency", type=int, default=32)
    args = parser.parse_args()

    backend = UnloggedBackend([{"verdict": "good"}], latency=args.latency)
    labeler = Labeler(Grader(backend))
    with tempfile.TemporaryDirectory() as run:
        wall, cpu = time.perf_counter(), time.process_time()
        summary = label_dataset_sync(
            labeler,
            items(args.items),
            RunDirectory(run),
            concurrency=args.concurrency,
            progress=False,
        )
        wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
    ideal = args.concurrency / args.latency if args.latency else None
    report = {
        "items": args.items,
        "latency_s": args.latency,
        "concurrency": args.concurrency,
        "records": sum(summary.counts.values()),
        "wall_s": round(wall, 2),
        "items_per_s": round(args.items / wall, 1),
        "ideal_items_per_s": ideal,
        "cpu_ms_per_item": round(1000 * cpu / args.items, 3),
        "peak_rss_mb": round(peak_rss_mb(), 1),
    }
    print(json.dumps(report))


if __name__ == "__main__":
    main()
