import json
import os
from pathlib import Path

import pytest

from localflow import core
from localflow.cli import main


def wf(tmp_path, doc, **kw):
    w = core.validate(doc, tmp_path)
    return core.run(w, emit=lambda *_: None, **kw)


def status(res):
    return [r["status"] for r in res["results"]]


# ---------------- validation
@pytest.mark.parametrize("doc,msg", [
    ([], "mapping"), ({"steps": []}, "non-empty"), ({"steps": [{"action": "shell", "command": "ls"}]}, "unknown action"),
    ({"steps": [{"action": "make_dir"}]}, "requires `path`"), ({"steps": [{"action": "make_dir", "path": "a", "bogus": 1}]}, "unexpected key"),
    ({"steps": [{"action": "make_dir", "path": 5}]}, "wrong type"), ({"steps": [{"action": "make_dir", "path": "a", "retries": 99}]}, "retries"),
    ({"steps": [{"action": "sleep", "seconds": 9999}]}, "sleep seconds"),
    ({"steps": [{"action": "make_dir", "path": "{{ vars.nope }}"}]}, "undefined variable"),
    ({"steps": [{"action": "make_dir", "path": "{{ steps.later.x }}"}, {"id": "later", "action": "make_dir", "path": "b"}]}, "not defined earlier"),
    ({"steps": [{"action": "make_dir", "path": "{{ __import__('os') }}"}]}, "malformed or unsupported template"),
    ({"steps": [{"action": "make_dir", "path": "{{ vars.x"}]}, "malformed or unsupported template"),
    ({"steps": [{"action": "make_dir", "path": "{{ a.b }}"}]}, "invalid reference"),
    ({"steps": [{"id": "a", "action": "make_dir", "path": "x"}, {"id": "a", "action": "make_dir", "path": "y"}]}, "duplicate id"),
    ({"steps": [{"action": "make_dir", "path": "x", "on_error": "ignore"}]}, "on_error"),
    ({"steps": [{"action": "count_files", "path": "x", "pattern": "../*.txt"}]}, "file-name glob"),
    ({"steps": [{"action": "make_dir", "path": "x"}], "extra": 1}, "unknown top-level"),
    ({"steps": [{"action": "make_dir", "path": "x", "when": {"exists": "a", "equals": ["a", "b"]}}]}, "exactly one"),
])
def test_invalid_workflows_rejected(tmp_path, doc, msg):
    with pytest.raises(core.WorkflowError, match=msg):
        core.validate(doc, tmp_path)


def test_all_errors_reported_at_once(tmp_path):
    with pytest.raises(core.WorkflowError) as e:
        core.validate({"steps": [{"action": "nope"}, {"action": "make_dir"}]}, tmp_path)
    assert "step 1" in str(e.value) and "step 2" in str(e.value)


def test_load_errors(tmp_path):
    with pytest.raises(core.WorkflowError, match="not found"):
        core.load(tmp_path / "none.yaml")
    (tmp_path / "bad.yaml").write_text("steps: [unclosed")
    with pytest.raises(core.WorkflowError, match="cannot parse"):
        core.load(tmp_path / "bad.yaml")
    (tmp_path / "ok.yaml").write_text("name: x\nsteps:\n  - action: make_dir\n    path: d\n")
    assert core.load(tmp_path / "ok.yaml").name == "x"


def test_yaml_cannot_instantiate_python_objects(tmp_path):
    (tmp_path / "evil.yaml").write_text("steps:\n  - !!python/object/apply:os.system ['echo hi']\n")
    with pytest.raises(core.WorkflowError):
        core.load(tmp_path / "evil.yaml")


# ---------------- actions
def test_files_roundtrip(tmp_path):
    (tmp_path / "in").mkdir()
    for i in range(3):
        (tmp_path / "in" / f"a{i}.csv").write_text("x")
    (tmp_path / "in" / "skip.txt").write_text("x")
    r = wf(tmp_path, {"vars": {"d": "out"}, "steps": [
        {"id": "m", "action": "make_dir", "path": "{{ vars.d }}"},
        {"id": "c", "action": "copy_files", "src": "in", "dest": "{{ vars.d }}", "pattern": "*.csv"},
        {"action": "assert_file_count", "path": "out", "pattern": "*.csv", "at_least": 3, "at_most": 3},
        {"id": "h", "action": "hash_file", "path": "out/a0.csv"},
        {"action": "write_text", "path": "out/r.txt", "text": "copied {{ steps.c.count }}"},
        {"id": "z", "action": "zip_dir", "src": "out", "dest": "bundle.zip"},
    ]})
    assert r["ok"] and (tmp_path / "out" / "r.txt").read_text() == "copied 3" and (tmp_path / "bundle.zip").stat().st_size > 0
    assert len(r["results"][3]["output"]["sha256"]) == 64
    assert (tmp_path / "in" / "a0.csv").exists() and not (tmp_path / "out" / "skip.txt").exists()


def test_copy_does_not_overwrite_unless_asked(tmp_path):
    (tmp_path / "in").mkdir(); (tmp_path / "out").mkdir()
    (tmp_path / "in" / "a.txt").write_text("new"); (tmp_path / "out" / "a.txt").write_text("old")
    r = wf(tmp_path, {"steps": [{"id": "c", "action": "copy_files", "src": "in", "dest": "out"}]})
    assert (tmp_path / "out" / "a.txt").read_text() == "old" and r["results"][0]["output"]["skipped"] == 1
    wf(tmp_path, {"steps": [{"action": "copy_files", "src": "in", "dest": "out", "overwrite": True}]})
    assert (tmp_path / "out" / "a.txt").read_text() == "new"


def test_move_and_write_overwrite_protection(tmp_path):
    (tmp_path / "in").mkdir(); (tmp_path / "in" / "a.txt").write_text("x")
    wf(tmp_path, {"steps": [{"action": "move_files", "src": "in", "dest": "out"}]})
    assert (tmp_path / "out" / "a.txt").exists() and not (tmp_path / "in" / "a.txt").exists()
    r = wf(tmp_path, {"steps": [{"action": "write_text", "path": "out/a.txt", "text": "y"}]})
    assert not r["ok"] and (tmp_path / "out" / "a.txt").read_text() == "x"


def test_conditions_and_vars(tmp_path):
    r = wf(tmp_path, {"vars": {"mode": "fast"}, "steps": [
        {"action": "set_var", "name": "flag", "value": "on"},
        {"action": "make_dir", "path": "a", "when": {"equals": ["{{ vars.mode }}", "fast"]}},
        {"action": "make_dir", "path": "b", "when": {"equals": ["{{ vars.flag }}", "off"]}},
        {"action": "make_dir", "path": "c", "when": {"not_exists": "b"}},
    ]})
    assert status(r) == ["ok", "ok", "skipped", "ok"] and (tmp_path / "a").is_dir() and not (tmp_path / "b").exists() and (tmp_path / "c").is_dir()


# ---------------- safety
@pytest.mark.parametrize("p", ["../escape.txt", "/etc/passwd-test", "sub/../../escape.txt",
                               pytest.param("C:/Windows/escape.txt", marks=pytest.mark.skipif(os.name != "nt", reason="a drive path is only absolute on Windows; elsewhere it is just a relative name inside the root"))])
def test_paths_outside_root_refused(tmp_path, p):
    base = tmp_path / "root"; base.mkdir()
    r = wf(base, {"steps": [{"action": "write_text", "path": p, "text": "no"}]})
    assert not r["ok"] and "outside the allowed" in r["results"][0]["error"]
    assert not (tmp_path / "escape.txt").exists()


def test_symlink_escape_refused(tmp_path):
    base = tmp_path / "root"; base.mkdir(); target = tmp_path / "outside"; target.mkdir()
    try:
        os.symlink(target, base / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this system")
    r = wf(base, {"steps": [{"action": "write_text", "path": "link/f.txt", "text": "no"}]})
    assert not r["ok"] and not (target / "f.txt").exists()


def test_delete_needs_flag_and_confirm(tmp_path):
    (tmp_path / "a.tmp").write_text("x")
    step = {"action": "delete_files", "path": ".", "pattern": "*.tmp", "confirm": True}
    assert not wf(tmp_path, {"steps": [step]})["ok"] and (tmp_path / "a.tmp").exists()              # runner flag missing
    with pytest.raises(core.WorkflowError, match="requires `confirm`"):
        core.validate({"steps": [{"action": "delete_files", "path": ".", "pattern": "*.tmp"}]}, tmp_path)
    r = wf(tmp_path, {"steps": [{**step, "confirm": False}]}, allow_delete=True)
    assert not r["ok"] and (tmp_path / "a.tmp").exists()                                            # confirm must be literally true
    assert wf(tmp_path, {"steps": [step]}, dry_run=True)["ok"] and (tmp_path / "a.tmp").exists()    # dry run never deletes
    assert wf(tmp_path, {"steps": [step]}, allow_delete=True)["ok"] and not (tmp_path / "a.tmp").exists()


def test_dry_run_changes_nothing(tmp_path):
    (tmp_path / "in").mkdir(); (tmp_path / "in" / "a.txt").write_text("x")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    r = wf(tmp_path, {"steps": [
        {"action": "make_dir", "path": "out"}, {"action": "copy_files", "src": "in", "dest": "out"}, {"action": "move_files", "src": "in", "dest": "out2"},
        {"action": "write_text", "path": "w.txt", "text": "x"}, {"action": "zip_dir", "src": "in", "dest": "z.zip"}, {"action": "append_text", "path": "w.txt", "text": "y"}]}, dry_run=True)
    assert r["ok"] and sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before


def test_dry_run_reports_unverifiable_steps_honestly(tmp_path):
    (tmp_path / "in").mkdir(); (tmp_path / "in" / "a.txt").write_text("x")
    r = wf(tmp_path, {"steps": [{"action": "copy_files", "src": "in", "dest": "out"}, {"action": "assert_exists", "path": "out/a.txt"},
                                {"action": "hash_file", "path": "out/a.txt"}]}, dry_run=True)
    assert status(r) == ["ok", "unverified", "unverified"] and r["ok"]


def test_real_run_failure_of_missing_path_is_a_failure(tmp_path):
    r = wf(tmp_path, {"steps": [{"action": "assert_exists", "path": "nope"}]})
    assert not r["ok"] and status(r) == ["failed"]


# ---------------- failure handling, retries, logging
def test_stop_vs_continue(tmp_path):
    steps = [{"action": "assert_exists", "path": "missing"}, {"action": "make_dir", "path": "after"}]
    assert status(wf(tmp_path, {"steps": steps})) == ["failed", "not run"] and not (tmp_path / "after").exists()
    steps[0]["on_error"] = "continue"
    r = wf(tmp_path, {"steps": steps})
    assert status(r) == ["failed", "ok"] and not r["ok"] and (tmp_path / "after").is_dir()


def test_retry_succeeds_when_condition_appears(tmp_path):
    calls = []

    def fake_sleep(s):
        calls.append(s)
        if len(calls) == 2:
            (tmp_path / "ready.txt").write_text("x")
    w = core.validate({"steps": [{"id": "w", "action": "assert_exists", "path": "ready.txt", "retries": 3, "retry_delay": 2}]}, tmp_path)
    r = core.run(w, emit=lambda *_: None, sleep=fake_sleep)
    assert r["ok"] and r["results"][0]["attempts"] == 3 and calls == [2, 2]


def test_retries_exhausted(tmp_path):
    slept = []
    w = core.validate({"steps": [{"action": "assert_exists", "path": "never", "retries": 2, "retry_delay": 1}]}, tmp_path)
    r = core.run(w, emit=lambda *_: None, sleep=slept.append)
    assert not r["ok"] and r["results"][0]["attempts"] == 3 and slept == [1, 1]


def test_jsonl_log(tmp_path):
    log = tmp_path / "run.jsonl"
    w = core.validate({"steps": [{"id": "a", "action": "make_dir", "path": "d"}, {"id": "b", "action": "assert_exists", "path": "zzz"}]}, tmp_path)
    core.run(w, log_path=log, emit=lambda *_: None)
    recs = [json.loads(l) for l in log.read_text().splitlines()]
    assert [r["event"] for r in recs] == ["start", "step", "step", "end"] and recs[-1]["ok"] is False and recs[2]["status"] == "failed"


def test_progress_paths_are_relative(tmp_path):
    out = []
    w = core.validate({"steps": [{"action": "make_dir", "path": "d"}]}, tmp_path)
    core.run(w, emit=out.append)
    assert all(str(tmp_path) not in line for line in out)


# ---------------- CLI
def test_cli(tmp_path, capsys):
    f = tmp_path / "w.yaml"
    f.write_text("name: t\nsteps:\n  - action: make_dir\n    path: made\n")
    assert main(["validate", str(f)]) == 0
    assert main(["run", str(f), "--dry-run"]) == 0 and not (tmp_path / "made").exists()
    assert main(["run", str(f)]) == 0 and (tmp_path / "made").is_dir()
    assert main(["actions"]) == 0 and "delete_files" in capsys.readouterr().out
    f.write_text("steps:\n  - action: shell\n")
    assert main(["validate", str(f)]) == 2
    f.write_text("steps:\n  - action: assert_exists\n    path: nope\n")
    assert main(["run", str(f)]) == 1


def test_demo(capsys):
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "unverified" in out and "outside the allowed" in out and "unknown action 'shell'" in out
