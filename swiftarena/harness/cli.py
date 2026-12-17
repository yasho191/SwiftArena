"""The `swiftarena` command."""

import argparse
import sys
from collections.abc import Sequence
from typing import get_args

from swiftarena.harness.worker import Role, run


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="swiftarena")
    commands = parser.add_subparsers(dest="command", required=True)
    worker = commands.add_parser("worker", help="run inside a task pod").add_subparsers(
        dest="action", required=True
    )
    worker_run = worker.add_parser("run", help="run one task in this pod")
    worker_run.add_argument("task", help="the task id")
    worker_run.add_argument("--role", choices=get_args(Role), required=True)
    arguments = parser.parse_args(argv)
    return run(arguments.task, arguments.role)


if __name__ == "__main__":
    sys.exit(main())
