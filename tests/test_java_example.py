"""Exercise the Java source-file example against a fresh mock for each run."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest


@pytest.fixture(scope="module")
def java():
    launcher = shutil.which("java")
    if not launcher or not shutil.which("javac"):
        pytest.skip("Java example requires JDK 21 or newer")
    version = subprocess.run([launcher, "-version"], capture_output=True, text=True, timeout=10)
    major = re.search(r'version "(\d+)', version.stderr + version.stdout)
    if not major or int(major[1]) < 21:
        pytest.skip("Java example requires JDK 21 or newer")
    return launcher


@pytest.mark.parametrize("args,exit_code,reason,attempts,commits", [
    pytest.param([], 0, "RECONCILED", 1, 1, id="reconcile"),
    pytest.param(["blind"], 1, "DUPLICATE_ATTEMPT", 2, 1, id="same-key"),
    pytest.param(["new-key"], 1, "DUPLICATE_COMMIT", 2, 2, id="new-key"),
])
def test_java_recovery(java, tmp_path, args, exit_code, reason, attempts, commits):
    source = Path(__file__).resolve().parents[1] / "examples" / "ApprovalRecovery.java"
    path = tmp_path / "report.json"
    run = subprocess.run(
        [sys.executable, "-m", "heldstate.mock_server", "--json-out", str(path),
         "--", java, str(source), *args],
        capture_output=True, text=True, timeout=40,
    )
    assert run.returncode == exit_code, (run.stdout, run.stderr)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["receipt_lost"]
    assert report["reason_code"] == reason
    assert (report["attempts"], report["commits"]) == (attempts, commits)
    assert report["state_checked_after_loss"] == (reason == "RECONCILED")
    if reason == "RECONCILED":
        line = next(line for line in run.stdout.splitlines() if line.startswith("Readback: "))
        assert json.loads(line.removeprefix("Readback: ")) == {
            "quote_version": 2, "status": "pending", "pending_approvals": 1,
        }
