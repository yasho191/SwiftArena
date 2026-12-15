import subprocess
import sys
import time
from pathlib import Path

from swiftarena.annotate.labeler import LABEL_RECORD

RUN = """
import sys

from pydantic import BaseModel

from swiftarena.annotate.annotators import LLMAnnotator
from swiftarena.annotate.labeler import Labeler
from swiftarena.annotate.runner import label_dataset_sync
from swiftarena.annotate.stores import RunDirectory
from swiftarena.testing import ScriptedBackend
from swiftarena.types import Item, Message


class Echo(BaseModel):
    text: str


class Echoer(LLMAnnotator[Item, Echo]):
    label_type = Echo
    default_instructions = "Echo the id."

    def build_prompt(self, item: Item) -> list[Message]:
        return [Message.user(item.id)]


labeler = Labeler(Echoer(ScriptedBackend([{"text": "ok"}], latency=0.01)))
items = (Item(id=f"item-{n}") for n in range(1000))
label_dataset_sync(labeler, items, RunDirectory(sys.argv[1]), concurrency=8, progress=False)
"""


def line_count(path: Path) -> int:
    return path.read_bytes().count(b"\n") if path.exists() else 0


def test_killed_run_resumes_to_exactly_one_record_per_item(tmp_path: Path) -> None:
    script = tmp_path / "run.py"
    script.write_text(RUN)
    run = tmp_path / "run"
    records = run / "records.jsonl"
    command = [sys.executable, str(script), str(run)]

    crashed = subprocess.Popen(command)
    deadline = time.monotonic() + 30
    while line_count(records) < 200 and time.monotonic() < deadline:
        time.sleep(0.005)
    crashed.kill()
    crashed.wait()
    written_before_kill = line_count(records)
    subprocess.run(command, check=True, timeout=60)

    ids = [LABEL_RECORD.validate_json(line).item_id for line in records.read_text().splitlines()]
    assert 200 <= written_before_kill < 1000
    assert len(ids) == 1000
    assert set(ids) == {f"item-{n}" for n in range(1000)}
