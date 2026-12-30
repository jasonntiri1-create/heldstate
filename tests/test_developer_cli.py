"""Developer CLI packaging and read-only UX regression tests."""
import json
import subprocess
import sys
from uuid import uuid4

import pytest

from heldstate.ledger import ActionLedger, Signal
from heldstate.shadow import SQLiteEvidenceStore


def cli(*args, cwd):
    return subprocess.run([sys.executable, "-m", "heldstate.quickstart", *map(str, args)],
                          cwd=cwd, capture_output=True, text=True, timeout=40)


def test_demo_runs_existing_loopback(tmp_path):
    result = cli("demo", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Status:   PASS" in result.stdout
    assert "Attempts: 1" in result.stdout and "Commits:  1" in result.stdout
    assert "synthetic" in result.stdout.lower()
    assert not list(tmp_path.iterdir())


def test_template_output_never_overwrites(tmp_path):
    path = tmp_path / "example.py"
    first = cli("template", "--output", path, cwd=tmp_path)
    assert first.returncode == 0
    expected = cli("template", cwd=tmp_path).stdout
    assert path.read_text(encoding="utf-8") == expected
    path.write_text("sentinel", encoding="utf-8")
    second = cli("template", "--output", path, cwd=tmp_path)
    assert second.returncode == 2
    assert path.read_text(encoding="utf-8") == "sentinel"


def test_inspect_existing_export_only(tmp_path):
    with SQLiteEvidenceStore() as store:
        tenant, action = uuid4(), uuid4()
        ledger = ActionLedger(store)
        ledger.append(tenant, action, proof_id=uuid4(), signal=Signal.PAYMENT_PENDING, revision=1)
        report = ledger.timeline(tenant, action).to_dict()
    report["extra"] = "SECRET-DO-NOT-PRINT"
    path = tmp_path / "timeline.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    before = path.read_bytes()
    result = cli("inspect", path, cwd=tmp_path)
    assert result.returncode == 0
    assert "Payment        PENDING" in result.stdout
    assert "Destination    UNKNOWN" in result.stdout
    assert "not independently verified" in result.stdout
    assert "SECRET" not in result.stdout
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("raw", ["not-json", "[]", "{}", '{"destination":"private@example.org"}'])
def test_invalid_export_is_not_echoed(tmp_path, raw):
    path = tmp_path / "bad.json"
    path.write_text(raw, encoding="utf-8")
    result = cli("inspect", path, cwd=tmp_path)
    assert result.returncode == 2
    assert not result.stdout
    assert "private@example.org" not in result.stderr
