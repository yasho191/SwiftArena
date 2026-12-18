"""Write the golden files: ComposeTarget's for every infra/models.yaml entry under
tests/serving/golden, DockerExecutor's manifests for the golden tasks under
tests/executors/golden, and the API's OpenAPI contract, docs/src/reference/openapi.json.

Run it from the repository root after changing a target or an entry, then review the diff:
`python scripts/render_golden.py`.
"""

import json
import shutil
import sys
from pathlib import Path

from swiftarena.api import MemoryCampaignService, MemoryEvaluatorService, create_app
from swiftarena.executors.docker import DockerExecutor
from swiftarena.serving import load_models
from swiftarena.serving.compose import ComposeTarget

ROOT = Path(__file__).parent.parent
GOLDEN = ROOT / "tests" / "serving" / "golden" / "compose"
EXECUTOR_GOLDEN = ROOT / "tests" / "executors" / "golden"
RUN_DIR = "/srv/swiftarena/run"
DATA_DIR = "/srv/swiftarena/data"
OPENAPI = ROOT / "docs" / "src" / "reference" / "openapi.json"


def openapi() -> str:
    """The API's contract, as the golden file holds it."""
    schema = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main() -> int:
    shutil.rmtree(GOLDEN, ignore_errors=True)
    for name, model in load_models(ROOT / "infra" / "models.yaml").items():
        for path, text in ComposeTarget().render(model).items():
            written = GOLDEN / name / path
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(text, encoding="utf-8")
    print(f"rendered {GOLDEN.relative_to(ROOT)}")
    sys.path.insert(0, str(ROOT / "tests"))
    from records import golden_tasks

    shutil.rmtree(EXECUTOR_GOLDEN, ignore_errors=True)
    executor = DockerExecutor(RUN_DIR, data_dir=DATA_DIR)
    for name, task in golden_tasks().items():
        for path, text in executor.render(task).items():
            written = EXECUTOR_GOLDEN / "docker" / name / path
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(text, encoding="utf-8")
    print(f"rendered {EXECUTOR_GOLDEN.relative_to(ROOT)}")
    OPENAPI.write_text(openapi(), encoding="utf-8")
    print(f"rendered {OPENAPI.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
