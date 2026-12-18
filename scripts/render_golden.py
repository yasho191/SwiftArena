"""Write the golden files: the Kubernetes manifests of one task of every kind, under
tests/executors/golden/kubernetes, and the API's OpenAPI contract,
docs/src/reference/openapi.json.

Run it from the repository root after changing the manifests or the API, then review the
diff: `python scripts/render_golden.py`.
"""

import json
import shutil
import sys
from pathlib import Path

from swiftarena.api import MemoryCampaignService, MemoryEvaluatorService, create_app

ROOT = Path(__file__).parent.parent
OPENAPI = ROOT / "docs" / "src" / "reference" / "openapi.json"
KUBERNETES = ROOT / "tests" / "executors" / "golden" / "kubernetes"


def openapi() -> str:
    """The API's contract, as the golden file holds it."""
    schema = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main() -> int:
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(ROOT / "tests" / "executors"))
    from test_kubernetes import CONFIG, TASKS

    from swiftarena.executors.kubernetes import render

    shutil.rmtree(KUBERNETES, ignore_errors=True)
    for kind, task in TASKS.items():
        for name, text in render(task, CONFIG).items():
            written = KUBERNETES / kind / name
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(text, encoding="utf-8")
    print(f"rendered {KUBERNETES.relative_to(ROOT)}")
    OPENAPI.write_text(openapi(), encoding="utf-8")
    print(f"rendered {OPENAPI.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
