import subprocess
import sys
from importlib.metadata import version

import swiftarena


def test_installed_version_matches_package() -> None:
    assert version("swiftarena") == swiftarena.__version__


def test_importing_swiftarena_leaves_litellm_for_the_first_model_call() -> None:
    imports = "import sys, swiftarena, swiftarena.serving; print('litellm' in sys.modules)"

    loaded = subprocess.run([sys.executable, "-c", imports], capture_output=True, text=True)

    assert loaded.stdout.strip() == "False", loaded.stderr
