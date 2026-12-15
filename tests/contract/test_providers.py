"""The provider contract suite: offline on a scripted engine, live on every provider we reach."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, get_args
from xml.etree import ElementTree

import httpx2
import pytest
from pydantic import JsonValue

from swiftarena.backends import PROVIDERS, OpenAIBackend, Provider, StructuredOutput
from swiftarena.connectors import RetryPolicy
from swiftarena.serving import ComposeTarget, load_models
from swiftarena.testing.contracts import BackendContract
from swiftarena.testing.contracts.backend import REJECTED_KEY, Fault, Grade, MakeBackend, Review
from swiftarena.testing.serving import ScriptedBench, ScriptedEngine

ONE_ATTEMPT = RetryPolicy(max_attempts=1)
UNREACHABLE = "http://127.0.0.1:9/v1"
SCRIPTED_URL = "http://127.0.0.1:8000/v1"
REVIEW = Review(verdict="correct", grade=Grade(score=1.0, reason="2 + 2 is 4"), confident=True)
ROOT = Path(__file__).parents[2]
QWEN_05B = load_models(ROOT / "infra" / "models.yaml")["qwen-05b"]
RENDER = ROOT / "scripts" / "render_providers.py"
CASE_PROPERTY = "contract_case"

RecordProperty = Callable[[str, object], None]


@dataclass(frozen=True)
class Case:
    """A provider the suite runs on, the model it calls there, and request params for that model."""

    provider: Provider
    model: str
    params: Mapping[str, JsonValue] = field(default_factory=dict)

    def recorded(self) -> str:
        """The case as the JUnit property that `scripts/render_providers.py --record` reads."""
        return json.dumps({"provider": asdict(self.provider), "model": self.model})


def openai_connector(case: Case, http_client: httpx2.AsyncClient | None = None) -> MakeBackend:
    def make(fault: Fault | None) -> OpenAIBackend:
        if fault == "rejected_key" and case.provider.api_key_env is None:
            pytest.skip(f"{case.provider.name} takes no key")
        return OpenAIBackend(
            case.model,
            provider=case.provider,
            base_url=UNREACHABLE if fault == "unreachable" else None,
            api_key=REJECTED_KEY if fault == "rejected_key" else None,
            params=case.params,
            http_client=http_client,
            retry=ONE_ATTEMPT,
        )

    return make


# Each hosted provider's base URL, key variable, strategy, and model come from its public docs. A
# provider outside PROVIDERS is a candidate: it is registered once its contract run passes.
HOSTED = [
    # developers.openai.com/api/docs/deprecations names gpt-6-luna as the small models' successor.
    Case(PROVIDERS["openai"], "gpt-6-luna"),
    # console.groq.com/docs/structured-outputs lists gpt-oss-20b for strict json_schema.
    Case(
        Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "json_schema"),
        "openai/gpt-oss-20b",
    ),
    # docs.together.ai/docs/json-mode sends json_schema to this model.
    Case(
        Provider("together", "https://api.together.ai/v1", "TOGETHER_API_KEY", "json_schema"),
        "Qwen/Qwen3.5-9B",
    ),
    # openrouter.ai/docs/features/structured-outputs: require_parameters routes only to endpoints
    # that support json_schema.
    Case(
        Provider("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "json_schema"),
        "openai/gpt-oss-20b",
        {"provider": {"require_parameters": True}},
    ),
    # aistudio.google.com/docs/openai takes response_format schemas on its OpenAI endpoint.
    Case(
        Provider(
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "GEMINI_API_KEY",
            "json_schema",
        ),
        "gemini-3.5-flash-lite",
    ),
]


class TestScriptedProvider(BackendContract):
    """The suite on an in-memory engine that checks the key, once per output strategy."""

    @pytest.fixture(params=get_args(StructuredOutput))
    async def connector(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
    ) -> AsyncIterator[MakeBackend]:
        monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")
        provider = Provider("scripted", SCRIPTED_URL, "SCRIPTED_API_KEY", request.param)
        engine = ScriptedEngine(reply=REVIEW.model_dump_json())
        engine.served.add("scripted-model")

        async def answer(sent: httpx2.Request) -> httpx2.Response:
            if not str(sent.url).startswith(SCRIPTED_URL):
                raise httpx2.ConnectError("connection refused", request=sent)
            return await engine.answer(sent)

        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
            yield openai_connector(Case(provider, "scripted-model"), client)


@pytest.fixture(scope="module")
def ollama() -> Iterator[None]:
    """`qwen-05b` deployed by `ComposeTarget`, which serves it where the `ollama` entry points."""
    if shutil.which("docker") is None:
        if os.environ.get("CI"):
            pytest.fail("the Ollama contract run needs Docker, and CI must provide it")
        pytest.skip("Docker is not installed")
    # Throughput is the serving-compose job's gate. This run proves the registry entry.
    target = ComposeTarget(bench=ScriptedBench())
    served = asyncio.run(target.deploy(QWEN_05B))
    try:
        assert served == PROVIDERS["ollama"]
        yield
    finally:
        asyncio.run(target.teardown(QWEN_05B))


@pytest.mark.live
class TestOllama(BackendContract):
    """The `ollama` entry on a local deploy; CI runs it on every PR and push, and nightly."""

    @pytest.fixture
    def connector(self, ollama: None, record_property: RecordProperty) -> MakeBackend:
        case = Case(PROVIDERS["ollama"], QWEN_05B.model, {"temperature": 0})
        record_property(CASE_PROPERTY, case.recorded())
        return openai_connector(case)


@pytest.mark.live
class TestHosted(BackendContract):
    """Each hosted provider whose key is set; CI runs it nightly with repository secrets."""

    @pytest.fixture(params=HOSTED, ids=lambda case: case.provider.name)
    def connector(
        self, request: pytest.FixtureRequest, record_property: RecordProperty
    ) -> MakeBackend:
        case: Case = request.param
        key_env = case.provider.api_key_env or ""
        if not os.environ.get(key_env):
            pytest.skip(f"set {key_env} to run the {case.provider.name} contract")
        record_property(CASE_PROPERTY, case.recorded())
        return openai_connector(case)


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
            testcase = ElementTree.SubElement(suite, "testcase", name=f"{test}[{case.model}]")
            properties = ElementTree.SubElement(testcase, "properties")
            ElementTree.SubElement(
                properties, "property", name=CASE_PROPERTY, value=case.recorded()
            )
            if outcome != "passed":
                ElementTree.SubElement(testcase, outcome)
    return ElementTree.tostring(report, encoding="unicode")


def by_name(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {run["provider"]["name"]: run for run in runs}


def render(*arguments: str, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RENDER), *arguments], env=env, capture_output=True, text=True
    )


def test_the_readme_table_shows_every_registry_entry_and_its_recorded_run() -> None:
    checked = render("--check", env=os.environ)

    assert checked.returncode == 0, checked.stdout


def test_record_adds_only_registered_providers_that_passed_every_contract_test(
    tmp_path: Path,
) -> None:
    passed = dict.fromkeys(CONTRACT_TESTS, "passed")
    ollama = Case(PROVIDERS["ollama"], "qwen2.5:0.5b")
    openai = Case(PROVIDERS["openai"], "gpt-6-luna")
    groq = Case(Provider("groq", "https://groq.test/v1", "GROQ_API_KEY", "json_schema"), "oss")
    (tmp_path / "ollama.xml").write_text(
        junit_report((ollama, {**passed, CONTRACT_TESTS[0]: "skipped"}))
    )
    (tmp_path / "hosted.xml").write_text(
        junit_report(
            (openai, {**passed, CONTRACT_TESTS[1]: "failure"}),
            (Case(openai.provider, "gpt-incomplete"), dict(list(passed.items())[1:])),
            (groq, passed),
        )
    )
    committed = json.loads((ROOT / "tests" / "contract" / "passed.json").read_text())

    recorded = render("--record", str(tmp_path), env={**os.environ, **GITHUB_RUN})

    assert recorded.returncode == 0, recorded.stderr
    runs = by_name(json.loads(recorded.stdout))
    added = runs.pop("ollama")
    assert added["model"] == "qwen2.5:0.5b"
    assert added["run"] == "https://github.com/owner/repo/actions/runs/42"
    assert runs == {name: run for name, run in by_name(committed).items() if name != "ollama"}
    assert "groq passed on oss but is not in PROVIDERS" in recorded.stderr


def test_record_refuses_to_run_outside_github_actions(tmp_path: Path) -> None:
    local = {name: value for name, value in os.environ.items() if not name.startswith("GITHUB_")}

    assert render("--record", str(tmp_path), env=local).returncode == 1
