"""The API application: the campaign and evaluator routes, problem details for every error,
and auth."""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from swiftarena._version import __version__
from swiftarena.api import errors
from swiftarena.api.auth import Authenticate, refuse_all
from swiftarena.api.models.common import PROBLEM_MEDIA_TYPE
from swiftarena.api.routes.campaigns import router as campaign_router
from swiftarena.api.routes.evaluators import router as evaluator_router
from swiftarena.api.services.campaigns import CampaignService
from swiftarena.api.services.evaluators import EvaluatorService


def _problem_responses(app: FastAPI) -> Callable[[], dict[str, Any]]:
    """The generated schema, with every error response described as the problem it is."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            problem = {"schema": {"$ref": "#/components/schemas/Problem"}}
            for operations in schema["paths"].values():
                for operation in operations.values():
                    for status, response in operation["responses"].items():
                        if status.startswith(("4", "5")):
                            response["content"] = {PROBLEM_MEDIA_TYPE: problem}
            for unused in ("HTTPValidationError", "ValidationError"):
                schema["components"]["schemas"].pop(unused, None)
            app.openapi_schema = schema
        return app.openapi_schema

    return openapi


def create_app(
    campaigns: CampaignService,
    evaluators: EvaluatorService,
    *,
    authenticate: Authenticate = refuse_all,
) -> FastAPI:
    """The API over `campaigns` and `evaluators`; with no `authenticate`, every request is
    refused."""
    app = FastAPI(
        title="SwiftArena",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.campaigns = campaigns
    app.state.evaluators = evaluators
    app.state.authenticate = authenticate
    errors.install(app)
    app.include_router(campaign_router)
    app.include_router(evaluator_router)
    app.openapi = _problem_responses(app)  # type: ignore[method-assign]
    return app
