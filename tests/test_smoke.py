"""Smoke test: the package imports and its version matches pyproject.toml."""

import tomllib
from pathlib import Path

import second_wind

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_package_version_matches_pyproject() -> None:
    with PYPROJECT.open("rb") as f:
        data = tomllib.load(f)

    assert second_wind.__version__ == data["project"]["version"]
