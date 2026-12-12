"""Record stores: where a run writes its records and finds them again on resume."""

import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Protocol

from swiftannotate._version import __version__
from swiftannotate.components import ComponentSpec
from swiftannotate.errors import ResumeConflictError
from swiftannotate.labeler import LABEL_RECORD, LabelRecord

logger = logging.getLogger("swiftannotate")


class RecordStore(Protocol):
    """Holds the records of one labeler configuration."""

    def open(self, fingerprint: str, spec: ComponentSpec) -> None:
        """Claim the store for this labeler; raises `ResumeConflictError` if another owns it."""
        ...

    def existing(self) -> Iterator[LabelRecord]: ...
    def append(self, record: LabelRecord) -> None: ...
    def close(self) -> None: ...


class RunDirectory:
    """A directory with `labeler.json` (fingerprint and spec) and append-only `records.jsonl`."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.labeler_file = self.path / "labeler.json"
        self.records_file = self.path / "records.jsonl"
        self._appender: BinaryIO | None = None

    def open(self, fingerprint: str, spec: ComponentSpec) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        if self.labeler_file.exists():
            owner = json.loads(self.labeler_file.read_text(encoding="utf-8"))["fingerprint"]
            if owner != fingerprint:
                raise ResumeConflictError(
                    f"{self.path} belongs to labeler {owner[:12]}, not {fingerprint[:12]}; "
                    "use a new run directory for a new configuration"
                )
        else:
            labeler = {
                "fingerprint": fingerprint,
                "spec": spec.model_dump(mode="json"),
                "swiftannotate": __version__,
            }
            _write_atomically(self.labeler_file, json.dumps(labeler, indent=2) + "\n")
        if self.records_file.exists() and _truncate_partial_line(self.records_file):
            logger.warning("removed a partially written last line from %s", self.records_file)
        self._appender = self.records_file.open("ab")

    def existing(self) -> Iterator[LabelRecord]:
        if not self.records_file.exists():
            return
        with self.records_file.open(encoding="utf-8") as lines:
            for line in lines:
                yield LABEL_RECORD.validate_json(line)

    def append(self, record: LabelRecord) -> None:
        if self._appender is None:
            raise RuntimeError("open the run directory before appending")
        self._appender.write(LABEL_RECORD.dump_json(record) + b"\n")
        self._appender.flush()

    def close(self) -> None:
        if self._appender is not None:
            self._appender.close()
            self._appender = None


def _write_atomically(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _truncate_partial_line(path: Path, chunk_size: int = 1 << 16) -> bool:
    with path.open("rb+") as file:
        end = file.seek(0, os.SEEK_END)
        cut = 0
        position = end
        while position > 0:
            start = max(0, position - chunk_size)
            file.seek(start)
            newline = file.read(position - start).rfind(b"\n")
            if newline != -1:
                cut = start + newline + 1
                break
            position = start
        if cut == end:
            return False
        file.truncate(cut)
        return True
