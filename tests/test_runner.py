import asyncio
import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from swiftannotate.annotators import Feedback
from swiftannotate.components import ComponentSpec, RunContext, build
from swiftannotate.errors import ResumeConflictError, Undecidable
from swiftannotate.labeler import Labeler
from swiftannotate.runner import RunSummary, label_dataset, label_dataset_sync
from swiftannotate.sources import JsonlSource
from swiftannotate.stores import RunDirectory
from swiftannotate.types import Item, Output, Score

ITEMS = [Item(id=f"item-{n}") for n in range(10)]


class Recorder:
    """A judge that fails the ids in `failing`, records what it labeled, and tracks overlap."""

    label_type = Score
    deterministic = True

    def __init__(self, failing: frozenset[str] = frozenset(), delay: float = 0.0) -> None:
        self.failing = failing
        self.delay = delay
        self.labeled: list[str] = []
        self.in_flight = 0
        self.peak_in_flight = 0

    async def annotate(
        self, item: Item, ctx: RunContext, feedback: Feedback[Score] | None = None
    ) -> Output[Score]:
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        await asyncio.sleep(self.delay)
        self.in_flight -= 1
        self.labeled.append(item.id)
        if item.id in self.failing:
            raise Undecidable("not today")
        return Output(Score(value=1.0, reason="ok"))

    def spec(self) -> ComponentSpec:
        return ComponentSpec(type="recorder", params={})


def records(run: Path) -> list[dict[str, Any]]:
    lines = (run / "records.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


async def test_a_run_writes_one_record_per_item(tmp_path: Path) -> None:
    summary = await label_dataset(
        Labeler(Recorder()), ITEMS, RunDirectory(tmp_path), progress=False
    )

    assert [record["item_id"] for record in records(tmp_path)] == [item.id for item in ITEMS]
    assert summary.counts == {"unvalidated": 10}
    assert summary.skipped == 0


async def test_labeler_json_records_fingerprint_spec_and_version(tmp_path: Path) -> None:
    labeler = Labeler(Recorder())

    await label_dataset(labeler, ITEMS, RunDirectory(tmp_path), progress=False)

    written = json.loads((tmp_path / "labeler.json").read_text())
    assert written["fingerprint"] == labeler.fingerprint
    assert ComponentSpec.model_validate(written["spec"]) == labeler.spec()
    assert "swiftannotate" in written


async def test_resume_skips_done_items_and_retries_failed_ones(tmp_path: Path) -> None:
    flaky = Recorder(failing=frozenset({"item-3", "item-7"}))
    first = await label_dataset(Labeler(flaky), ITEMS, RunDirectory(tmp_path), progress=False)
    healed = Recorder()

    second = await label_dataset(Labeler(healed), ITEMS, RunDirectory(tmp_path), progress=False)

    assert first.counts == {"unvalidated": 8, "failed": 2}
    assert sorted(healed.labeled) == ["item-3", "item-7"]
    assert second == RunSummary(counts=Counter(unvalidated=2), skipped=8)
    latest = {record["item_id"]: record["status"] for record in records(tmp_path)}
    assert latest == {item.id: "unvalidated" for item in ITEMS}


async def test_a_finished_run_converges(tmp_path: Path) -> None:
    await label_dataset(Labeler(Recorder()), ITEMS, RunDirectory(tmp_path), progress=False)
    again = Recorder()

    await label_dataset(Labeler(again), ITEMS, RunDirectory(tmp_path), progress=False)

    assert again.labeled == []
    assert len(records(tmp_path)) == len(ITEMS)


async def test_a_partially_written_last_line_is_repaired(tmp_path: Path) -> None:
    await label_dataset(Labeler(Recorder()), ITEMS, RunDirectory(tmp_path), progress=False)
    records_file = tmp_path / "records.jsonl"
    text = records_file.read_text()
    cut_off = records(tmp_path)[-1]["item_id"]
    records_file.write_text(text[: len(text) - 20])
    rerun = Recorder()

    await label_dataset(Labeler(rerun), ITEMS, RunDirectory(tmp_path), progress=False)

    assert rerun.labeled == [cut_off]
    assert sorted(record["item_id"] for record in records(tmp_path)) == sorted(
        item.id for item in ITEMS
    )


async def test_a_changed_config_raises_resume_conflict(tmp_path: Path) -> None:
    await label_dataset(Labeler(Recorder()), ITEMS, RunDirectory(tmp_path), progress=False)
    owner = (tmp_path / "labeler.json").read_text()
    changed = Labeler(Recorder(), max_attempts=1)

    with pytest.raises(ResumeConflictError):
        await label_dataset(changed, ITEMS, RunDirectory(tmp_path), progress=False)
    assert (tmp_path / "labeler.json").read_text() == owner


async def test_in_flight_items_never_exceed_concurrency(tmp_path: Path) -> None:
    judge = Recorder(delay=0.01)
    many = [Item(id=str(n)) for n in range(40)]

    await label_dataset(Labeler(judge), many, RunDirectory(tmp_path), concurrency=3, progress=False)

    assert judge.peak_in_flight == 3


async def test_duplicate_ids_are_skipped_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    items = [Item(id="a"), Item(id="b"), Item(id="a")]

    with caplog.at_level(logging.WARNING, logger="swiftannotate"):
        summary = await label_dataset(
            Labeler(Recorder()), items, RunDirectory(tmp_path), progress=False
        )

    assert [record["item_id"] for record in records(tmp_path)] == ["a", "b"]
    assert summary.skipped == 1
    assert "'a'" in caplog.text


async def test_a_bug_stops_the_run(tmp_path: Path) -> None:
    class Broken(Recorder):
        async def annotate(
            self, item: Item, ctx: RunContext, feedback: Feedback[Score] | None = None
        ) -> Output[Score]:
            raise ZeroDivisionError

    with pytest.raises(ExceptionGroup) as raised:
        await label_dataset(Labeler(Broken()), ITEMS, RunDirectory(tmp_path), progress=False)
    assert raised.group_contains(ZeroDivisionError)


def test_sync_wrapper_runs_the_same_labeling(tmp_path: Path) -> None:
    summary = label_dataset_sync(Labeler(Recorder()), ITEMS, RunDirectory(tmp_path), progress=False)

    assert summary.counts == {"unvalidated": 10}


def test_jsonl_source_reads_items_and_skips_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text('{"id": "a"}\n\n{"id": "b"}\n')

    assert list(JsonlSource(path, Item)) == [Item(id="a"), Item(id="b")]


def test_jsonl_source_names_the_bad_line(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text('{"id": "a"}\n{"name": "no id"}\n')

    with pytest.raises(ValueError, match=r"items\.jsonl:2"):
        list(JsonlSource(path, Item))


def test_jsonl_source_spec_round_trips(tmp_path: Path) -> None:
    source = JsonlSource(tmp_path / "items.jsonl", Item)

    rebuilt = build(source.spec())

    assert isinstance(rebuilt, JsonlSource)
    assert rebuilt.item_type is Item
    assert rebuilt.spec() == source.spec()
