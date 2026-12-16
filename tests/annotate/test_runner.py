import asyncio
import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from swiftarena.annotate.annotators import Feedback, RunContext, Score
from swiftarena.annotate.errors import ResumeConflictError, Undecidable
from swiftarena.annotate.labeler import Labeler
from swiftarena.annotate.runner import RunSummary, label_dataset, label_dataset_sync
from swiftarena.annotate.stores import RunDirectory
from swiftarena.annotate.testing import MemoryStore
from swiftarena.components import ComponentSpec
from swiftarena.errors import ItemError, TransientBackendError
from swiftarena.types import Item, Output


class Question(Item):
    text: str = "?"


ITEMS = [Question(id=f"item-{n}") for n in range(10)]


class Recorder:
    label_type = Score
    deterministic = True

    def __init__(
        self,
        failing: frozenset[str] = frozenset(),
        delay: float = 0.0,
        error: type[ItemError] = Undecidable,
    ) -> None:
        self.failing = failing
        self.delay = delay
        self.error = error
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
            raise self.error("not today")
        return Output(Score(value=1.0, reason="ok"))

    def spec(self) -> ComponentSpec:
        return ComponentSpec(type="recorder", params={})


class Sampler(Recorder):
    deterministic = False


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
    assert "swiftarena" in written


async def test_resume_skips_done_items_and_retries_transient_failures(tmp_path: Path) -> None:
    flaky = Recorder(failing=frozenset({"item-3", "item-7"}), error=TransientBackendError)
    first = await label_dataset(Labeler(flaky), ITEMS, RunDirectory(tmp_path), progress=False)
    healed = Recorder()

    second = await label_dataset(Labeler(healed), ITEMS, RunDirectory(tmp_path), progress=False)

    assert first.counts == {"unvalidated": 8, "failed": 2}
    assert sorted(healed.labeled) == ["item-3", "item-7"]
    assert second == RunSummary(counts=Counter(unvalidated=2), skipped=8)
    latest = {record["item_id"]: record["status"] for record in records(tmp_path)}
    assert latest == {item.id: "unvalidated" for item in ITEMS}


async def test_a_memory_store_resumes_like_a_run_directory() -> None:
    store = MemoryStore()
    flaky = Recorder(failing=frozenset({"item-3"}), error=TransientBackendError)
    await label_dataset(Labeler(flaky), ITEMS, store, progress=False)
    healed = Recorder()

    second = await label_dataset(Labeler(healed), ITEMS, store, progress=False)

    assert healed.labeled == ["item-3"]
    assert second == RunSummary(counts=Counter(unvalidated=1), skipped=9)
    assert [record.item_id for record in store.records] == [*(item.id for item in ITEMS), "item-3"]


async def test_resume_skips_a_deterministic_undecidable_item_until_its_input_changes(
    tmp_path: Path,
) -> None:
    await label_dataset(
        Labeler(Recorder(failing=frozenset({"item-3"}))),
        ITEMS,
        RunDirectory(tmp_path),
        progress=False,
    )
    unchanged = Recorder()

    rerun = await label_dataset(Labeler(unchanged), ITEMS, RunDirectory(tmp_path), progress=False)
    edited = [*ITEMS[:3], ITEMS[3].model_copy(update={"text": "What is 2 + 2?"}), *ITEMS[4:]]
    fixed = Recorder()
    after_edit = await label_dataset(Labeler(fixed), edited, RunDirectory(tmp_path), progress=False)

    assert (unchanged.labeled, rerun) == ([], RunSummary(skipped=10))
    assert (fixed.labeled, after_edit) == (["item-3"], RunSummary(Counter(unvalidated=1), 9))
    assert [record["status"] for record in records(tmp_path)].count("failed") == 1


async def test_resume_retries_undecidable_items_of_a_non_deterministic_labeler(
    tmp_path: Path,
) -> None:
    await label_dataset(
        Labeler(Sampler(failing=frozenset({"item-3"}))),
        ITEMS,
        RunDirectory(tmp_path),
        progress=False,
    )
    again = Sampler()

    await label_dataset(Labeler(again), ITEMS, RunDirectory(tmp_path), progress=False)

    assert again.labeled == ["item-3"]


async def test_retry_all_failed_retries_a_failure_the_rerun_cannot_change(tmp_path: Path) -> None:
    stuck = Recorder(failing=frozenset({"item-3"}))
    await label_dataset(Labeler(stuck), ITEMS, RunDirectory(tmp_path), progress=False)
    forced = Recorder()

    await label_dataset(
        Labeler(forced), ITEMS, RunDirectory(tmp_path), progress=False, retry_all_failed=True
    )

    assert forced.labeled == ["item-3"]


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

    with caplog.at_level(logging.WARNING, logger="swiftarena"):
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
