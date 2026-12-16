"""Render the README's provider table from the contract cases and their passing runs on record.

The table has a row per case in tests/contract/cases.yaml: a LiteLLM model string and the other
`LiteLLMBackend` arguments it runs with. A row shows a contract run only when
tests/contract/passed.json holds a passing run of exactly that case, with the LiteLLM version it
passed on, so the table never claims a run that didn't happen.

    python scripts/render_providers.py               rewrite the table in README.md
    python scripts/render_providers.py --check       fail when the table or a recorded run is stale
    python scripts/render_providers.py --record DIR  print passed.json with DIR's passing runs added

`--record` reads the JUnit reports in DIR, which the contract workflow writes with
`pytest -m live tests/contract --junitxml DIR/NAME.xml -o junit_family=xunit1`. A case passes when
it ran every `BackendContract` test and none failed. Only a listed case's pass is added, with the
GitHub Actions run that passed it, so `--record` runs only in CI. To record a run, copy
`passed.json` from the workflow's `contract-results` artifact over tests/contract/passed.json, and
run this script to rewrite the table.
"""

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from swiftarena.backends import StructuredOutput
from swiftarena.testing.contracts import BackendContract

ROOT = Path(__file__).parent.parent
README = ROOT / "README.md"
CASES = ROOT / "tests" / "contract" / "cases.yaml"
PASSED = ROOT / "tests" / "contract" / "passed.json"
START = "<!-- --8<-- [start:providers] -->\n"
END = "<!-- --8<-- [end:providers] -->"
CASE_PROPERTY = "contract_case"
CONTRACT_TESTS = frozenset(name for name in dir(BackendContract) if name.startswith("test_"))


class Case(BaseModel):
    """A contract case: the arguments of one `LiteLLMBackend`, with its defaults filled in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    api_base: str | None = None
    api_key_env: str | None = None
    strategy: StructuredOutput = "json_schema"
    params: dict[str, JsonValue] = Field(default_factory=dict)


class Recorded(BaseModel):
    """A case as a contract run recorded it, with the LiteLLM version it ran on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case: Case
    litellm: str


class ContractRun(Recorded):
    """A case that passed every contract test, on `date`, in the GitHub Actions run at `run`."""

    date: str
    run: str


GROUPS = TypeAdapter(dict[str, list[Case]])
RUNS = TypeAdapter(list[ContractRun])


def load_cases() -> list[Case]:
    groups = GROUPS.validate_python(yaml.safe_load(CASES.read_text(encoding="utf-8")))
    return [case for cases in groups.values() for case in cases]


def load_runs() -> list[ContractRun]:
    return RUNS.validate_json(PASSED.read_text(encoding="utf-8"))


def dump_runs(runs: list[ContractRun]) -> str:
    ordered = sorted(runs, key=lambda run: run.case.model)
    return RUNS.dump_json(ordered, indent=2).decode() + "\n"


def table(cases: list[Case], runs: list[ContractRun]) -> str:
    rows = [
        "| Model | API base | Key variable | Strategy | Params | Contract run |",
        "|---|---|---|---|---|---|",
    ]
    for case in cases:
        run = next((run for run in runs if run.case == case), None)
        api_base = f"`{case.api_base}`" if case.api_base else "LiteLLM's default"
        key = f"`{case.api_key_env}`" if case.api_key_env else "none"
        params = f"`{json.dumps(case.params)}`" if case.params else "none"
        status = (
            f"passed on LiteLLM {run.litellm} on {run.date} ([run]({run.run}))"
            if run
            else "not yet run"
        )
        rows.append(
            f"| `{case.model}` | {api_base} | {key} | `{case.strategy}` | {params} | {status} |"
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


def passing_runs(reports: Path) -> list[Recorded]:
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
    for recorded_run, results in outcomes.items():
        ran = {test for test, _ in results}
        seen = {outcome for _, outcome in results}
        if ran >= CONTRACT_TESTS and "failed" not in seen and "passed" in seen:
            passing.append(Recorded.model_validate_json(recorded_run))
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
    cases = load_cases()
    runs = {run.case.model_dump_json(): run for run in load_runs()}
    for passed in passing_runs(reports):
        model = passed.case.model
        if passed.case not in cases:
            print(f"{model} passed but matches no case in {CASES.name}", file=sys.stderr)
            continue
        date = datetime.now(UTC).date().isoformat()
        runs[passed.case.model_dump_json()] = ContractRun(
            case=passed.case, litellm=passed.litellm, date=date, run=run_url
        )
        print(f"{model} passed on LiteLLM {passed.litellm}", file=sys.stderr)
    print(dump_runs(list(runs.values())), end="")
    return 0


def check() -> int:
    cases = load_cases()
    runs = load_runs()
    problems = [
        f"{PASSED.name}: the {run.case.model} run matches no case in {CASES.name}; remove it, "
        "and the next passing contract run records the case again"
        for run in runs
        if run.case not in cases
    ]
    readme = README.read_text(encoding="utf-8")
    if with_table(readme, table(cases, runs)) != readme:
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
    README.write_text(with_table(readme, table(load_cases(), load_runs())), encoding="utf-8")
    print(f"rendered the provider table in {README.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
