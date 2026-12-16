import subprocess
import sys
from importlib.metadata import version

import swiftarena


def test_installed_version_matches_package() -> None:
    assert version("swiftarena") == swiftarena.__version__


def test_importing_swiftarena_leaves_the_serving_extra_for_the_calls_that_need_it() -> None:
    imports = (
        "import sys, swiftarena, swiftarena.serving; "
        "print(sorted({'aiperf', 'yaml'} & sys.modules.keys()))"
    )

    loaded = subprocess.run([sys.executable, "-c", imports], capture_output=True, text=True)

    assert loaded.stdout.strip() == "[]", loaded.stderr
