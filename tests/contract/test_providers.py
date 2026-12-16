"""The provider contract suite: offline through LiteLLM's mock response, live on each case."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from importlib.metadata import version
from pathlib import Path
from typing import Any, get_args
from xml.etree import ElementTree

import pytest
import yaml
from litellm import ModelResponse
from litellm.exceptions import APIConnectionError

from swiftarena.backends import LiteLLMBackend, StructuredOutput
from swiftarena.backends.litellm import CompletionFn
from swiftarena.connectors import RetryPolicy
from swiftarena.serving import ComposeTarget, Endpoint, load_models
from swiftarena.testing.contracts import BackendContract
from swiftarena.testing.contracts.backend import REJECTED_KEY, Fault, Grade, MakeBackend, Review
from swiftarena.testing.serving import ScriptedBench, ScriptedEngine

Case = Mapping[str, Any]
RecordProperty = Callable[[str, object], None]

ONE_ATTEMPT = RetryPolicy(max_attempts=1)
UNREACHABLE = "http://127.0.0.1:9/v1"
SCRIPTED_URL = "http://127.0.0.1:8000/v1"
REJECTED_KEY_ENV = "SWIFTARENA_CONTRACT_REJECTED_KEY"
REVIEW = Review(verdict="correct", grade=Grade(score=1.0, reason="2 + 2 is 4"), confident=True)
ROOT = Path(__file__).parents[2]
CASES: dict[str, list[Case]] = yaml.safe_load(
    (ROOT / "tests" / "contract" / "cases.yaml").read_text(encoding="utf-8")
)
QWEN_05B = load_models(ROOT / "infra" / "models.yaml")["qwen-05b"]
RENDER = ROOT / "scripts" / "render_providers.py"
CASE_PROPERTY = "contract_case"


def case_id(case: Case) -> str:
    return str(case["model"])


def recorded(case: Case) -> str:
    """The case as the JUnit property that `scripts/render_providers.py --record` reads."""
    return json.dumps({"case": case, "litellm": version("litellm")})


def litellm_connector(
    case: Case, monkeypatch: pytest.MonkeyPatch, acompletion: CompletionFn | None = None
) -> MakeBackend:
    """Backends for `case`; under a fault a keyed case sends `REJECTED_KEY`, never its own key."""
    monkeypatch.setenv(REJECTED_KEY_ENV, REJECTED_KEY)

    def make(fault: Fault | None) -> LiteLLMBackend:
        if fault == "rejected_key" and case.get("api_key_env") is None:
            pytest.skip(f"{case['model']} takes no key")
        arguments = dict(case)
        if fault is not None and case.get("api_key_env") is not None:
            arguments["api_key_env"] = REJECTED_KEY_ENV
        if fault == "unreachable":
            arguments["api_base"] = UNREACHABLE
        return LiteLLMBackend(**arguments, retry=ONE_ATTEMPT, acompletion=acompletion)

    return make


class TestScripted(BackendContract):
    """The suite on an in-memory engine that checks the key, once per output strategy."""

    @pytest.fixture(params=get_args(StructuredOutput))
    def connector(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
    ) -> MakeBackend:
        monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")
        engine = ScriptedEngine(reply=REVIEW.model_dump_json())
        engine.served.add("scripted-model")

        async def complete(**sent: Any) -> ModelResponse:
            if sent["api_base"] != SCRIPTED_URL:
                raise APIConnectionError("connection refused", llm_provider="", model=sent["model"])
            return await engine.complete(**sent)

        case = {
            "model": "openai/scripted-model",
            "api_base": SCRIPTED_URL,
            "api_key_env": "SCRIPTED_API_KEY",
            "strategy": request.param,
        }
        return litellm_connector(case, monkeypatch, complete)


@pytest.fixture(scope="module")
def ollama() -> Iterator[None]:
    """`qwen-05b` deployed by `ComposeTarget`, at the endpoint the first `ollama` case calls."""
    if shutil.which("docker") is None:
        if os.environ.get("CI"):
            pytest.fail("the Ollama contract run needs Docker, and CI must provide it")
        pytest.skip("Docker is not installed")
    # Throughput is the serving-compose job's gate. This run proves the cases.
    target = ComposeTarget(bench=ScriptedBench())
    endpoint = asyncio.run(target.deploy(QWEN_05B))
    try:
        first = CASES["ollama"][0]
        assert endpoint == Endpoint(first["model"], first["api_base"], first.get("api_key_env"))
        yield
    finally:
        asyncio.run(target.teardown(QWEN_05B))


@pytest.mark.live
class TestOllama(BackendContract):
    """Each `ollama` case on a local deploy; CI runs it on every PR and push, and nightly."""

    @pytest.fixture(params=CASES["ollama"], ids=case_id)
    def connector(
        self,
        request: pytest.FixtureRequest,
        ollama: None,
        monkeypatch: pytest.MonkeyPatch,
        record_property: RecordProperty,
    ) -> MakeBackend:
        record_property(CASE_PROPERTY, recorded(request.param))
        return litellm_connector(request.param, monkeypatch)


@pytest.mark.live
class TestHosted(BackendContract):
    """Each `hosted` case whose key is set; CI runs it nightly with repository secrets."""

    @pytest.fixture(params=CASES["hosted"], ids=case_id)
    def connector(
        self,
        request: pytest.FixtureRequest,
        monkeypatch: pytest.MonkeyPatch,
        record_property: RecordProperty,
    ) -> MakeBackend:
        case: Case = request.param
        key_env = case["api_key_env"]
        if not os.environ.get(key_env):
            pytest.skip(f"set {key_env} to run the {case['model']} contract")
        record_property(CASE_PROPERTY, recorded(case))
        return litellm_connector(case, monkeypatch)


CONTRACT_TESTS = sorted(name for name in dir(BackendContract) if name.startswith("test_"))
GITHUB_RUN = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "owner/repo",
    "GITHUB_RUN_ID": "42",
}


def junit_report(*runs: tuple[Case, Mapping[str, str]]) -> str:
    """A JUnit report like `pytest --junitxml -o junit_family=xunit1`: outcomes by contract test."""
    report = ElementTree.Element("testsuites")
    suite = ElementTree.SubElement(report, "testsuite")
    for case, outcomes in runs:
        for test, outcome in outcomes.items():
            testcase = ElementTree.SubElement(suite, "testcase", name=f"{test}[{case['model']}]")
            properties = ElementTree.SubElement(testcase, "properties")
            ElementTree.SubElement(properties, "property", name=CASE_PROPERTY, value=recorded(case))
            if outcome != "passed":
                ElementTree.SubElement(testcase, outcome)
    return ElementTree.tostring(report, encoding="unicode")


def by_model(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {run["case"]["model"]: run for run in runs}


def render(*arguments: str, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RENDER), *arguments], env=env, capture_output=True, text=True
    )


def test_the_readme_table_shows_every_case_and_its_recorded_run() -> None:
    checked = render("--check", env=os.environ)

    assert checked.returncode == 0, checked.stdout


def test_record_adds_only_listed_cases_that_passed_every_contract_test(tmp_path: Path) -> None:
    passed = dict.fromkeys(CONTRACT_TESTS, "passed")
    ollama, openai = CASES["ollama"][0], CASES["hosted"][0]
    unlisted = {"model": "groq/unlisted", "api_key_env": "GROQ_API_KEY"}
    (tmp_path / "ollama.xml").write_text(
        junit_report((ollama, {**passed, CONTRACT_TESTS[0]: "skipped"}))
    )
    (tmp_path / "hosted.xml").write_text(
        junit_report(
            (openai, {**passed, CONTRACT_TESTS[1]: "failure"}),
            ({**openai, "model": "openai/incomplete"}, dict(list(passed.items())[1:])),
            (unlisted, passed),
        )
    )
    committed = json.loads((ROOT / "tests" / "contract" / "passed.json").read_text())

    recorded_runs = render("--record", str(tmp_path), env={**os.environ, **GITHUB_RUN})

    assert recorded_runs.returncode == 0, recorded_runs.stderr
    runs = by_model(json.loads(recorded_runs.stdout))
    added = runs.pop(ollama["model"])
    assert added["case"]["params"] == ollama["params"]
    assert added["litellm"] == version("litellm")
    assert added["run"] == "https://github.com/owner/repo/actions/runs/42"
    assert runs == {
        model: run for model, run in by_model(committed).items() if model != ollama["model"]
    }
    assert "groq/unlisted passed but matches no case" in recorded_runs.stderr


def test_record_refuses_to_run_outside_github_actions(tmp_path: Path) -> None:
    local = {name: value for name, value in os.environ.items() if not name.startswith("GITHUB_")}

    assert render("--record", str(tmp_path), env=local).returncode == 1
