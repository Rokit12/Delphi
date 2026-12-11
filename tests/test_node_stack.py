"""Runs the TypeScript stack's checks from pytest: official-SDK wire conformance, dashboard unit tests, typecheck.
Skipped when Node or dashboard/node_modules is missing (run `cd dashboard && npm install`)."""
import shutil
import subprocess
from pathlib import Path

import pytest

DASH = Path(__file__).resolve().parents[1] / "dashboard"
pytestmark = pytest.mark.skipif(not shutil.which("npm") or not (DASH / "node_modules").exists(),
                                reason="Node or dashboard/node_modules missing")


def npm(*args):
    return subprocess.run(["npm", "run", "--silent", *args], cwd=DASH, capture_output=True, text=True, timeout=180)


def test_wire_format_matches_official_sdk():
    r = npm("conformance")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "identical to the official SDK" in r.stdout


def test_dashboard_unit_tests():
    r = npm("test")
    assert r.returncode == 0, r.stdout + r.stderr


def test_dashboard_typechecks():
    r = npm("typecheck")
    assert r.returncode == 0, r.stdout + r.stderr
