import base64
import gzip
import hashlib

import pytest

from swiftarena.errors import TaskError
from swiftarena.harness.artifacts import REPORT_MAX_BYTES
from swiftarena.harness.frame import MARKER, frame_report, read_frame

REPORT = b'{"verdict": "fail", "rule": "correctness.sentinel"}'


def line(length: int, report: bytes, digest: bytes | None = None) -> bytes:
    body = base64.b64encode(gzip.compress(report))
    digest = digest or hashlib.sha256(report).hexdigest().encode()
    return b" ".join([MARKER, str(length).encode(), digest, body]) + b"\n"


def test_a_framed_report_reads_back_from_a_noisy_log() -> None:
    log = b"loading kernels\n" + frame_report(REPORT) + b"done\n"

    assert read_frame(log) == REPORT


def test_a_wrong_length_is_refused() -> None:
    with pytest.raises(TaskError, match="claims"):
        read_frame(line(len(REPORT) - 1, REPORT))


def test_a_wrong_digest_is_refused() -> None:
    with pytest.raises(TaskError, match="digest"):
        read_frame(line(len(REPORT), REPORT, digest=b"0" * 64))


@pytest.mark.parametrize("count", [0, 2])
def test_a_log_holds_exactly_one_report_line(count: int) -> None:
    with pytest.raises(TaskError, match=f"{count} report lines"):
        read_frame(b"noise\n" + frame_report(REPORT) * count)


def test_a_body_that_inflates_past_its_claim_is_cut_off() -> None:
    bomb = b"\0" * (REPORT_MAX_BYTES * 2)

    with pytest.raises(TaskError, match="holds 11 bytes, and its line claims 10"):
        read_frame(line(10, bomb))


def test_a_claim_past_the_cap_is_refused() -> None:
    with pytest.raises(TaskError, match="cap"):
        read_frame(line(REPORT_MAX_BYTES + 1, REPORT))


def test_a_body_that_is_not_base64_gzip_is_refused() -> None:
    with pytest.raises(TaskError, match="decode"):
        read_frame(b" ".join([MARKER, b"3", b"0" * 64, b"!!notbase64"]))


def test_framing_refuses_a_report_past_the_cap() -> None:
    with pytest.raises(ValueError, match="at most"):
        frame_report(b"x" * (REPORT_MAX_BYTES + 1))
