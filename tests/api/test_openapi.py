import json
from pathlib import Path

from swiftarena.api import MemoryCampaignService, MemoryEvaluatorService, create_app

CONTRACT = Path(__file__).parents[2] / "docs" / "src" / "reference" / "openapi.json"


def test_the_api_matches_its_committed_contract() -> None:
    schema = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()

    committed = json.loads(CONTRACT.read_text(encoding="utf-8"))
    assert schema == committed, "the API changed: run scripts/render_golden.py and review the diff"


def test_every_error_response_is_a_problem() -> None:
    schema = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()

    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            for status, response in operation["responses"].items():
                if status.startswith(("4", "5")):
                    assert list(response["content"]) == ["application/problem+json"], (
                        path,
                        method,
                        status,
                    )


def test_fastapis_own_validation_shape_is_not_in_the_contract() -> None:
    schemas = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()["components"][
        "schemas"
    ]

    assert "HTTPValidationError" not in schemas
    assert {"Problem", "FieldError"} <= schemas.keys()
