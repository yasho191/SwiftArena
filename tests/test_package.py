import subprocess
import sys
from importlib.metadata import version

import swiftarena


def test_installed_version_matches_package() -> None:
    assert version("swiftarena") == swiftarena.__version__


def test_importing_swiftarena_leaves_the_harness_extra_to_the_packages_that_need_it() -> None:
    imports = (
        "import sys, swiftarena; "
        "print(sorted({'boto3', 'botocore', 'fastapi', 'yaml'} & sys.modules.keys()))"
    )

    loaded = subprocess.run([sys.executable, "-c", imports], capture_output=True, text=True)

    assert loaded.stdout.strip() == "[]", loaded.stderr
