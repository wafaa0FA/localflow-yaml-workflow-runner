from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

from . import core

EX = Path(__file__).resolve().parents[2] / "examples"


def cmd_validate(a) -> int:
    wf = core.load(a.workflow)
    print(f"OK: '{wf.name}' is valid ({len(wf.steps)} steps).")
    return 0


def cmd_actions(a) -> int:
    for name, (_, mut, spec) in sorted(core.ACTIONS.items()):
        keys = ", ".join(f"{k}{'*' if req else ''}" for k, (_, req) in spec.items())
        print(f"{name:<18}{'modifies files' if mut else 'read-only':<16}{keys}")
    print("\n* = required.  Common step keys: id, name, retries (0-5), retry_delay, on_error (stop|continue), when")
    return 0


def cmd_run(a) -> int:
    wf = core.load(a.workflow)
    roots = [Path(r) for r in a.root] if a.root else None
    res = core.run(wf, a.dry_run, roots, a.allow_delete, a.log)
    return 0 if res["ok"] else 1


def cmd_demo(a) -> int:
    src = EX / "nightly_archive"
    if not src.is_dir():
        print("examples/nightly_archive not found (run from a source checkout)", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="localflow-demo-")) / "nightly_archive"
    shutil.copytree(src, work)
    wf = core.load(work / "workflow.yaml")
    print("1) Validate, then preview with a dry run (nothing is changed):\n")
    core.run(wf, dry_run=True)
    print("\n2) Real run (one step has retries configured; the log is also written as JSON lines):\n")
    res = core.run(wf, log_path=work / "run.log.jsonl")
    print("\n3) Safety: a workflow that tries to escape its folder is refused:\n")
    bad = core.validate({"name": "evil", "steps": [{"id": "x", "action": "write_text", "path": "../../outside.txt", "text": "no"}]}, work)
    core.run(bad)
    print("\n4) And an unknown action (e.g. a shell command) fails validation before anything runs:")
    try:
        core.validate({"steps": [{"action": "shell", "command": "rm -rf /"}]}, work)
    except core.WorkflowError as e:
        print(f"  {e}")
    return 0 if res["ok"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="localflow", description="Run YAML workflows built from safe, predefined actions.")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate"); v.add_argument("workflow"); v.set_defaults(fn=cmd_validate)
    r = sub.add_parser("run"); r.add_argument("workflow"); r.add_argument("--dry-run", action="store_true")
    r.add_argument("--root", action="append", help="allowed directory (repeatable; default: the workflow's folder)")
    r.add_argument("--allow-delete", action="store_true", help="permit delete_files steps"); r.add_argument("--log", help="append a JSONL run log")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("actions", help="list the built-in actions"); s.set_defaults(fn=cmd_actions)
    d = sub.add_parser("demo"); d.set_defaults(fn=cmd_demo)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except core.WorkflowError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
