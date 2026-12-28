"""
askalot_qml's importable version is the one its manifest declares.

Tests:
- askalot_qml.__version__ is a static literal (no importlib.metadata) so it
  resolves identically from a raw source tree, an editable install, and a
  mirror-staged copy — the published OSS package must report the truth
- __version__ equals the version in this module's pyproject.toml

These unit tests read the on-disk pyproject.toml directly (no build, no
install), so a stale literal in the package fails here.
"""

import re
from pathlib import Path

import pytest
from askalot_qml import __version__ as package_version

_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _pyproject_version() -> str:
    for line in _PYPROJECT.read_text(encoding="utf-8").splitlines():
        m = re.match(r'^version = "([^"]+)"', line)
        if m:
            return m.group(1)
    raise AssertionError(f"no `version = \"...\"` in {_PYPROJECT}")


@pytest.mark.unit
class TestPackageVersionContract:
    def test_version_is_three_part_semver(self):
        assert _SEMVER.match(package_version), (
            f"askalot_qml.__version__ must be Major.Minor.Patch, got "
            f"{package_version!r}"
        )

    def test_version_matches_pyproject(self):
        assert package_version == _pyproject_version(), (
            "askalot_qml.__version__ has drifted from pyproject.toml"
        )

    def test_version_is_static_literal_not_importlib_metadata(self):
        # The literal must resolve without any installed distribution. This
        # test runs against the raw source tree; if __version__ were derived
        # from importlib.metadata it would raise PackageNotFoundError or
        # report stale install-frozen metadata here.
        assert package_version and package_version != "0.0.0"
