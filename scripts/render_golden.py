"""Write the files rendered from code: ComposeTarget's for every infra/models.yaml entry under
tests/serving/golden, and FargateSandbox's stack template at infra/aws/fargate-sandbox.yaml.

Run it from the repository root after changing a target, an entry, or the stack, then review the
diff: `python scripts/render_golden.py`.
"""

import shutil
import sys
from pathlib import Path

from swiftarena.sandboxes import fargate_stack
from swiftarena.sandboxes.fargate import STACK_TEMPLATE
from swiftarena.serving import load_models
from swiftarena.serving.compose import ComposeTarget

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
    (ROOT / STACK_TEMPLATE).write_text(fargate_stack.render(), encoding="utf-8")
    print(f"rendered {STACK_TEMPLATE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
