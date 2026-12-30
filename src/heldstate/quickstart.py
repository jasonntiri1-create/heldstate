"""Local developer tools using the existing public Heldstate SDK."""
import argparse
from importlib.metadata import PackageNotFoundError, version
from importlib.resources import as_file, files
import json
from pathlib import Path
import subprocess
import sys

from .shadow import main as shadow_main


# Only render known states, never arbitrary strings, identifiers or payloads.
_TIMELINE_STATES = {
    "destination": {"UNKNOWN", "LANDED", "NOT_LANDED", "STILL_QUEUED"},
    "acceptance": {"UNKNOWN", "PENDING", "ACCEPTED", "REJECTED"},
    "payment": {"UNKNOWN", "PENDING", "PAID", "FAILED"},
    "notification": {"UNKNOWN", "PENDING", "NOTIFIED", "FAILED"},
    "handoff": {"UNKNOWN", "PENDING", "ACKNOWLEDGED"},
}
_LANES = ("attempts", "destination_observations", "business_observations")
_MAX_EXPORT_BYTES = 8 * 1024 * 1024


def _inspect(path: Path) -> int:
    """Display an existing ledger export, without opening an SDK database."""
    try:
        with path.open("rb") as source:
            data = source.read(_MAX_EXPORT_BYTES + 1)
        if len(data) > _MAX_EXPORT_BYTES:
            raise ValueError("export exceeds size limit")
        report = json.loads(data)
        if not isinstance(report, dict):
            raise ValueError("expected a timeline object")
        for stage, allowed in _TIMELINE_STATES.items():
            if not isinstance(report.get(stage), str) or report[stage] not in allowed:
                raise ValueError("unexpected timeline state")
        for lane in _LANES:
            if not isinstance(report.get(lane), list) or not all(
                isinstance(row, dict) for row in report[lane]
            ):
                raise ValueError("unexpected timeline lane")
    except (OSError, ValueError, RecursionError):
        print("Could not read a Heldstate timeline JSON export.", file=sys.stderr)
        return 2
    print("Local timeline export (reported states; not independently verified)")
    for stage in _TIMELINE_STATES:
        print(f"{stage.capitalize():<14} {report[stage]}")
    print("Recorded invocation rows:", len(report["attempts"]))
    print("Destination observation rows:", len(report["destination_observations"]))
    print("Business observation rows:", len(report["business_observations"]))
    print("This display does not refresh evidence, authorize retries or confirm payment.")
    return 0


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description="Heldstate local developer tools", prog="heldstate")
    try:
        installed_version = version("heldstate")
    except PackageNotFoundError:
        installed_version = "source checkout"
    cli.add_argument("--version", action="version", version=f"Heldstate {installed_version}")
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the existing synthetic lost-response recovery on loopback")
    replay = sub.add_parser("replay", help="replay the bundled Matrix incident locally")
    replay.add_argument("--json", action="store_true")
    template = sub.add_parser("template", help="print or save the existing Python write-tool template")
    template.add_argument("--output", type=Path, help="create a new file; never overwrite")
    inspect = sub.add_parser("inspect", help="summarize an existing local ledger timeline JSON export")
    inspect.add_argument("export", type=Path)
    args = cli.parse_args(argv)
    if args.command == "demo":
        print("Local synthetic approval recovery; no external services or credentials.", flush=True)
        return subprocess.run([sys.executable, "-m", "heldstate.mock_server", "--",
                               sys.executable, "-m", "heldstate.example", "reconcile"]).returncode
    if args.command == "inspect":
        return _inspect(args.export)
    resource = files("heldstate").joinpath("resources")
    if args.command == "template":
        content = resource.joinpath("wrap_your_tool.py.txt").read_text(encoding="utf-8")
        if args.output is None:
            print(content, end="")
        else:
            try:
                with args.output.open("x", encoding="utf-8", newline="\n") as output:
                    output.write(content)
            except OSError:
                print("Could not create a new template file (existing files are never overwritten).",
                      file=sys.stderr)
                return 2
            print("Template saved. Review and replace the example imports before running.")
        return 0
    with as_file(resource.joinpath("rue-matrix-196802.json")) as case:
        return shadow_main(["replay", str(case)] + (["--json"] if args.json else []))


if __name__ == "__main__":
    raise SystemExit(main())
