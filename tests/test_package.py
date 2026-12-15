from importlib.metadata import version

import swiftarena


def test_installed_version_matches_package() -> None:
    assert version("swiftarena") == swiftarena.__version__
