"""The report line a pod with no network prints: `SWIFTARENA-REPORT <length> <sha256> <b64>`.

A kernel pod runs candidate code, so it has no network and no upload URL. Its runner prints
the report as one framed line, and the scheduler's collector reads the line through the
Kubernetes API, checks it here, and uploads the report as every other uploader does.
"""

import base64
import binascii
import gzip
import hashlib
import zlib

from swiftarena.artifacts.base import REPORT_MAX_BYTES
from swiftarena.errors import TaskError

MARKER = b"SWIFTARENA-REPORT"


def frame_report(report: bytes) -> bytes:
    """The one stdout line that carries `report` out of a pod with no network."""
    if len(report) > REPORT_MAX_BYTES:
        raise ValueError(f"a report holds at most {REPORT_MAX_BYTES} bytes, not {len(report)}")
    body = base64.b64encode(gzip.compress(report, mtime=0))
    digest = hashlib.sha256(report).hexdigest().encode()
    return b" ".join([MARKER, str(len(report)).encode(), digest, body]) + b"\n"


def read_frame(log: bytes) -> bytes:
    """The report in a log that holds exactly one report line, checked by length and digest."""
    lines = [line for line in log.splitlines() if line.split(b" ", 1)[0] == MARKER]
    if len(lines) != 1:
        raise TaskError(f"the runner's log holds {len(lines)} report lines, not 1")
    fields = lines[0].split(b" ")
    if len(fields) != 4 or not fields[1].isdigit():
        raise TaskError("the report line is not 'SWIFTARENA-REPORT <length> <sha256> <body>'")
    length, digest = int(fields[1]), fields[2].decode(errors="replace")
    if length > REPORT_MAX_BYTES:
        raise TaskError(
            f"the report line claims {length} bytes, past the cap of {REPORT_MAX_BYTES}"
        )
    try:
        # Decompress no further than the claimed length, so a gzip bomb can't exhaust memory.
        inflater = zlib.decompressobj(wbits=31)
        report = inflater.decompress(base64.b64decode(fields[3], validate=True), length + 1)
    except (binascii.Error, zlib.error) as error:
        raise TaskError(f"the report line's body does not decode: {error}") from error
    if len(report) != length:
        raise TaskError(f"the report holds {len(report)} bytes, and its line claims {length}")
    if hashlib.sha256(report).hexdigest() != digest:
        raise TaskError("the report fails the digest on its line")
    return report
