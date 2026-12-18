"""Write the golden files: the API's OpenAPI contract, docs/src/reference/openapi.json.

Run it from the repository root after changing the API, then review the diff:
`python scripts/render_golden.py`.
"""

import json
import sys
from pathlib import Path

from swiftarena.api import MemoryCampaignService, MemoryEvaluatorService, create_app

ROOT = Path(__file__).parent.parent
OPENAPI = ROOT / "docs" / "src" / "reference" / "openapi.json"


def openapi() -> str:
    """The API's contract, as the golden file holds it."""
    schema = create_app(MemoryCampaignService(), MemoryEvaluatorService()).openapi()
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main() -> int:
    OPENAPI.write_text(openapi(), encoding="utf-8")
    print(f"rendered {OPENAPI.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
