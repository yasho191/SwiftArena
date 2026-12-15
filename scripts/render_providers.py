"""Render the README's provider table from `PROVIDERS` and the passing contract runs on record.

The table has a row per `PROVIDERS` entry. A row shows a contract run only when
tests/contract/passed.json holds a passing run of exactly that entry, so the table never claims
a run that didn't happen.

    python scripts/render_providers.py               rewrite the table in README.md
    python scripts/render_providers.py --check       fail when the table or a recorded run is stale
    python scripts/render_providers.py --record DIR  print passed.json with DIR's passing runs added

`--record` reads the JUnit reports in DIR, which the contract workflow writes with
`pytest -m live tests/contract --junitxml DIR/NAME.xml -o junit_family=xunit1`. A case passes when
it ran every `BackendContract` test and none failed. Only a registered provider's pass is added,
with the GitHub Actions run that passed it, so `--record` runs only in CI. To record a run, copy
`passed.json` from the workflow's `contract-results` artifact over tests/contract/passed.json, and
run this script to rewrite the table.
"""

import argparse
import os
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, TypeAdapter

from swiftarena.backends import PROVIDERS, Provider
from swiftarena.testing.contracts import BackendContract

ROOT = Path(__file__).parent.parent
README = ROOT / "README.md"
PASSED = ROOT / "tests" / "contract" / "passed.json"
START = "<!-- --8<-- [start:providers] -->\n"
END = "<!-- --8<-- [end:providers] -->"
CASE_PROPERTY = "contract_case"
CONTRACT_TESTS = frozenset(name for name in dir(BackendContract) if name.startswith("test_"))


class Case(BaseModel):
    """What a contract run called: the provider as it ran and the model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Provider
    model: str


class ContractRun(Case):
    """A case that passed every contract test, on `date`, in the GitHub Actions run at `run`."""

    date: str
    run: str


RUNS = TypeAdapter(list[ContractRun])


def load_runs() -> list[ContractRun]:
    return RUNS.validate_json(PASSED.read_text(encoding="utf-8"))


def dump_runs(runs: list[ContractRun]) -> str:
    ordered = sorted(runs, key=lambda run: run.provider.name)
    return RUNS.dump_json(ordered, indent=2).decode() + "\n"


def table(runs: list[ContractRun]) -> str:
    rows = [
        "| Provider | Base URL | Key variable | Structured output | Contract run |",
        "|---|---|---|---|---|",
    ]
    for name, provider in sorted(PROVIDERS.items()):
        run = next((run for run in runs if run.provider == provider), None)
        key = f"`{provider.api_key_env}`" if provider.api_key_env else "none"
        status = (
            f"passed with `{run.model}` on {run.date} ([run]({run.run}))"
            if run
            else "unverified: no passing run recorded"
        )
        rows.append(
            f"| `{name}` | `{provider.base_url}` | {key} | `{provider.structured_output}` "
            f"| {status} |"
        )
    return "\n".join(rows) + "\n"


def with_table(readme: str, rendered: str) -> str:
    before, start, rest = readme.partition(START)
    _, end, after = rest.partition(END)
    if not (start and end):
        raise SystemExit(f"{README.name}: the provider table markers are missing")
    return before + START + rendered + END + after


def outcome_of(testcase: ElementTree.Element) -> str:
    tags = {child.tag for child in testcase}
    if tags & {"failure", "error"}:
        return "failed"
    return "skipped" if "skipped" in tags else "passed"


def passing_cases(reports: Path) -> list[Case]:
    outcomes: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for report in sorted(reports.glob("*.xml")):
        for testcase in ElementTree.parse(report).iter("testcase"):
            recorded = [
                prop.get("value", "")
                for prop in testcase.iter("property")
                if prop.get("name") == CASE_PROPERTY
            ]
            if not recorded:
                continue
            test = testcase.get("name", "").partition("[")[0]
            outcomes[recorded[0]].append((test, outcome_of(testcase)))
    passing = []
    for case, results in outcomes.items():
        ran = {test for test, _ in results}
        seen = {outcome for _, outcome in results}
        if ran >= CONTRACT_TESTS and "failed" not in seen and "passed" in seen:
            passing.append(Case.model_validate_json(case))
    return passing


def record(reports: Path) -> int:
    if not os.environ.get("GITHUB_RUN_ID"):
        print(
            "--record runs in GitHub Actions, so each recorded pass links to its run",
            file=sys.stderr,
        )
        return 1
    run_url = "{GITHUB_SERVER_URL}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}".format_map(
        os.environ
    )
    runs = {run.provider.name: run for run in load_runs()}
    for case in passing_cases(reports):
        name = case.provider.name
        if PROVIDERS.get(name) != case.provider:
            print(f"{name} passed on {case.model} but is not in PROVIDERS", file=sys.stderr)
            continue
        date = datetime.now(UTC).date().isoformat()
        runs[name] = ContractRun(provider=case.provider, model=case.model, date=date, run=run_url)
        print(f"{name} passed on {case.model}", file=sys.stderr)
    print(dump_runs(list(runs.values())), end="")
    return 0


def check() -> int:
    runs = load_runs()
    problems = [
        f"{PASSED.name}: the {run.provider.name} run no longer matches its PROVIDERS entry; "
        "remove it, and the next passing contract run records the entry again"
        for run in runs
        if PROVIDERS.get(run.provider.name) != run.provider
    ]
    readme = README.read_text(encoding="utf-8")
    if with_table(readme, table(runs)) != readme:
        problems.append(f"{README.name}: the provider table is stale; run {Path(__file__).name}")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail when anything is stale")
    mode.add_argument("--record", type=Path, metavar="DIR", help="add DIR's passing runs")
    arguments = parser.parse_args()
    if arguments.check:
        return check()
    if arguments.record:
        return record(arguments.record)
    readme = README.read_text(encoding="utf-8")
    README.write_text(with_table(readme, table(load_runs())), encoding="utf-8")
    print(f"rendered the provider table in {README.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
