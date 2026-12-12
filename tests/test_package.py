from importlib.metadata import version

import swiftannotate


def test_installed_version_matches_package() -> None:
    assert version("swiftannotate") == swiftannotate.__version__
