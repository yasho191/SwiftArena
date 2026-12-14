"""Write ComposeTarget's files for every infra/models.yaml entry under tests/serving/golden.

Run it from the repository root after changing a target or an entry, then review the diff:
`python scripts/render_golden.py`.
"""

import shutil
import sys
from pathlib import Path

from swiftannotate.serving import load_models
from swiftannotate.serving.compose import ComposeTarget

ROOT = Path(__file__).parent.parent
GOLDEN = ROOT / "tests" / "serving" / "golden" / "compose"


def main() -> int:
    shutil.rmtree(GOLDEN, ignore_errors=True)
    for name, model in load_models(ROOT / "infra" / "models.yaml").items():
        for path, text in ComposeTarget().render(model).items():
            written = GOLDEN / name / path
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(text, encoding="utf-8")
    print(f"rendered {GOLDEN.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
