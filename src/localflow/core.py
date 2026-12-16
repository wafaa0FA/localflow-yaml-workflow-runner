"""LocalFlow engine: validate and run YAML workflows made ONLY of predefined, sandboxed actions.

Safety model
  * No shell, no code evaluation, no network, no plugin loading. Unknown actions are rejected at validation time.
  * Templating is plain {{ vars.x }} / {{ steps.id.key }} / {{ workflow.dir }} substitution: no expressions are ever evaluated.
  * Every path is resolved (symlinks followed) and must lie inside an allowed root (default: the workflow file's directory).
  * delete_files needs `confirm: true` in the step AND the runner flag allow_delete; dry-run never touches the filesystem except to read.
  * The whole workflow is validated before the first step runs.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

TEMPLATE = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*\}\}")
MAX_RETRIES, MAX_DELAY, MAX_SLEEP = 5, 60, 60
COMMON = {"id": str, "action": str, "name": str, "retries": int, "retry_delay": (int, float), "on_error": str, "when": dict}


class WorkflowError(Exception):
    """Invalid workflow definition (raised with all problems listed)."""


class ActionError(Exception):
    """A step failed while running."""


class MissingPath(ActionError):
    """A path or step output the action needs does not exist (in a dry run this may only mean an earlier step was merely simulated)."""


# ------------------------------------------------------------------ actions
def _is_glob(p: str) -> bool:
    return bool(p) and "/" not in p and "\\" not in p and p not in (".", "..")


def _walk(base: Path, pattern: str, recursive: bool):
    if not base.is_dir():
        raise MissingPath(f"not a directory: {base}")
    if recursive:
        for dp, _, fn in os.walk(base):
            for n in sorted(fn):
                if fnmatch.fnmatch(n, pattern):
                    yield Path(dp, n)
    else:
        for p in sorted(base.iterdir()):
            if p.is_file() and fnmatch.fnmatch(p.name, pattern):
                yield p


def a_make_dir(a, ctx, dry):
    p = ctx.path(a["path"])
    if not dry:
        p.mkdir(parents=True, exist_ok=True)
    return {"path": str(p)}, f"create directory {p}"


def _transfer(a, ctx, dry, move: bool):
    src, dest = ctx.path(a["src"]), ctx.path(a["dest"])
    files = list(_walk(src, a.get("pattern", "*"), a.get("recursive", False)))
    n = skipped = total = 0
    for f in files:
        target = dest / f.relative_to(src)
        if target.exists() and not a.get("overwrite", False):
            skipped += 1
            continue
        n += 1
        total += f.stat().st_size
        if not dry:
            target.parent.mkdir(parents=True, exist_ok=True)
            if move:
                shutil.move(str(f), str(target))
            else:
                shutil.copy2(f, target)
    verb = "move" if move else "copy"
    return {"count": n, "skipped": skipped, "bytes": total}, f"{verb} {n} file(s) ({skipped} skipped, already exist) from {src} to {dest}"


def a_copy_files(a, ctx, dry):
    return _transfer(a, ctx, dry, False)


def a_move_files(a, ctx, dry):
    return _transfer(a, ctx, dry, True)


def a_delete_files(a, ctx, dry):
    if a.get("confirm") is not True:
        raise ActionError("delete_files requires `confirm: true` in the step")
    if not ctx.allow_delete and not dry:
        raise ActionError("delete_files is disabled: run with --allow-delete to permit deletion")
    base = ctx.path(a["path"])
    files = list(_walk(base, a["pattern"], a.get("recursive", False)))
    if not dry:
        for f in files:
            ctx.path(str(f))        # re-check containment right before deleting
            f.unlink()
    return {"count": len(files)}, f"delete {len(files)} file(s) matching {a['pattern']} in {base}" + ("" if ctx.allow_delete else " [would be refused: --allow-delete not set]")


def a_write_text(a, ctx, dry):
    p = ctx.path(a["path"])
    if p.exists() and not a.get("overwrite", False):
        raise ActionError(f"{p} exists (set overwrite: true to replace)")
    if not dry:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(a["text"]), encoding="utf-8", newline="")
    return {"path": str(p)}, f"write {len(str(a['text']))} characters to {p}"


def a_append_text(a, ctx, dry):
    p = ctx.path(a["path"])
    if not dry:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="") as f:
            f.write(str(a["text"]))
    return {"path": str(p)}, f"append to {p}"


def a_zip_dir(a, ctx, dry):
    src, dest = ctx.path(a["src"]), ctx.path(a["dest"])
    if not src.is_dir():
        raise MissingPath(f"not a directory: {src}")
    if dest.exists() and not a.get("overwrite", False):
        raise ActionError(f"{dest} exists (set overwrite: true to replace)")
    files = sorted(p for p in src.rglob("*") if p.is_file())
    if not dry:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                if f.resolve() == dest.resolve() or f.resolve() == tmp.resolve():
                    continue
                z.write(f, f.relative_to(src).as_posix())
        os.replace(tmp, dest)
    return {"count": len(files), "path": str(dest)}, f"zip {len(files)} file(s) from {src} into {dest}"


def a_hash_file(a, ctx, dry):
    p = ctx.path(a["path"])
    if not p.is_file():
        raise MissingPath(f"not a file: {p}")
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while c := f.read(1 << 20):
            h.update(c)
    return {"sha256": h.hexdigest()}, f"sha256 of {p}"


def a_count_files(a, ctx, dry):
    n = sum(1 for _ in _walk(ctx.path(a["path"]), a.get("pattern", "*"), a.get("recursive", False)))
    return {"count": n}, f"count files in {a['path']}"


def a_assert_exists(a, ctx, dry):
    p = ctx.path(a["path"])
    if not p.exists():
        raise MissingPath(f"expected path does not exist: {p}")
    return {"path": str(p)}, f"assert {p} exists"


def a_assert_file_count(a, ctx, dry):
    n = sum(1 for _ in _walk(ctx.path(a["path"]), a.get("pattern", "*"), a.get("recursive", False)))
    lo, hi = a.get("at_least"), a.get("at_most")
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        raise ActionError(f"{n} file(s) found; expected between {lo if lo is not None else 0} and {hi if hi is not None else 'unbounded'}")
    return {"count": n}, f"assert file count in range ({n})"


def a_set_var(a, ctx, dry):
    ctx.vars[a["name"]] = a["value"]
    return {"value": a["value"]}, f"set variable {a['name']}"


def a_log(a, ctx, dry):
    ctx.emit(f"  log: {a['message']}")
    return {}, "log message"


def a_sleep(a, ctx, dry):
    if not dry:
        time.sleep(a["seconds"])
    return {}, f"sleep {a['seconds']}s"


# name -> (function, mutates, {key: (type, required)})
S, I, B = str, int, bool
ACTIONS = {
    "make_dir": (a_make_dir, True, {"path": (S, True)}),
    "copy_files": (a_copy_files, True, {"src": (S, True), "dest": (S, True), "pattern": (S, False), "recursive": (B, False), "overwrite": (B, False)}),
    "move_files": (a_move_files, True, {"src": (S, True), "dest": (S, True), "pattern": (S, False), "recursive": (B, False), "overwrite": (B, False)}),
    "delete_files": (a_delete_files, True, {"path": (S, True), "pattern": (S, True), "recursive": (B, False), "confirm": (B, True)}),
    "write_text": (a_write_text, True, {"path": (S, True), "text": ((S, I, float), True), "overwrite": (B, False)}),
    "append_text": (a_append_text, True, {"path": (S, True), "text": ((S, I, float), True)}),
    "zip_dir": (a_zip_dir, True, {"src": (S, True), "dest": (S, True), "overwrite": (B, False)}),
    "hash_file": (a_hash_file, False, {"path": (S, True)}),
    "count_files": (a_count_files, False, {"path": (S, True), "pattern": (S, False), "recursive": (B, False)}),
    "assert_exists": (a_assert_exists, False, {"path": (S, True)}),
    "assert_file_count": (a_assert_file_count, False, {"path": (S, True), "pattern": (S, False), "recursive": (B, False), "at_least": (I, False), "at_most": (I, False)}),
    "set_var": (a_set_var, False, {"name": (S, True), "value": ((S, I, float, B), True)}),
    "log": (a_log, False, {"message": (S, True)}),
    "sleep": (a_sleep, False, {"seconds": ((I, float), True)}),
}
WHEN_KEYS = {"exists": str, "not_exists": str, "equals": list}


# ------------------------------------------------------------------ validation
@dataclass
class Workflow:
    name: str
    vars: dict
    steps: list
    base: Path


def _refs(value):
    return TEMPLATE.findall(value) if isinstance(value, str) else []


def load(path) -> Workflow:
    p = Path(path)
    if not p.is_file():
        raise WorkflowError(f"workflow file not found: {p}")
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise WorkflowError(f"cannot parse YAML: {e}") from e
    wf = validate(doc, p.resolve().parent)
    return wf


def validate(doc, base: Path) -> Workflow:
    errs: list[str] = []
    if not isinstance(doc, dict):
        raise WorkflowError("workflow must be a YAML mapping with `steps`")
    for k in doc:
        if k not in ("name", "vars", "steps"):
            errs.append(f"unknown top-level key {k!r} (allowed: name, vars, steps)")
    vars_ = doc.get("vars") or {}
    if not isinstance(vars_, dict) or any(not isinstance(k, str) for k in vars_):
        errs.append("`vars` must be a mapping of names to values"); vars_ = {}
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise WorkflowError("`steps` must be a non-empty list")
    ids: set[str] = set()
    set_vars = set(vars_)
    for i, s in enumerate(steps, 1):
        where = f"step {i}" + (f" ({s.get('id')})" if isinstance(s, dict) and s.get("id") else "")
        if not isinstance(s, dict):
            errs.append(f"{where}: must be a mapping"); continue
        act = s.get("action")
        if act not in ACTIONS:
            errs.append(f"{where}: unknown action {act!r}. Allowed: {', '.join(sorted(ACTIONS))}"); continue
        _, _, spec = ACTIONS[act]
        for k in s:
            if k not in COMMON and k not in spec:
                errs.append(f"{where}: unexpected key {k!r} for action {act}")
        for k, t in COMMON.items():
            if k in s and (not isinstance(s[k], t) or isinstance(s[k], bool)):
                errs.append(f"{where}: `{k}` has the wrong type")
        sid = s.get("id")
        if sid is not None:
            if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z_]\w*", sid):
                errs.append(f"{where}: `id` must be a simple name (letters, digits, underscore)")
            elif sid in ids:
                errs.append(f"{where}: duplicate id {sid!r}")
            ids.add(sid)
        if s.get("on_error", "stop") not in ("stop", "continue"):
            errs.append(f"{where}: on_error must be 'stop' or 'continue'")
        r = s.get("retries", 0)
        if isinstance(r, int) and not 0 <= r <= MAX_RETRIES:
            errs.append(f"{where}: retries must be between 0 and {MAX_RETRIES}")
        d = s.get("retry_delay", 0)
        if isinstance(d, (int, float)) and not 0 <= d <= MAX_DELAY:
            errs.append(f"{where}: retry_delay must be between 0 and {MAX_DELAY} seconds")
        for k, (t, req) in spec.items():
            if k not in s:
                if req:
                    errs.append(f"{where}: action {act} requires `{k}`")
                continue
            v = s[k]
            tt = t if isinstance(t, tuple) else (t,)
            if not isinstance(v, tt) or (isinstance(v, bool) and bool not in tt):
                errs.append(f"{where}: `{k}` has the wrong type (expected {'/'.join(x.__name__ for x in tt)})")
        if act == "sleep" and isinstance(s.get("seconds"), (int, float)) and not 0 <= s["seconds"] <= MAX_SLEEP:
            errs.append(f"{where}: sleep seconds must be between 0 and {MAX_SLEEP}")
        for k in ("pattern",):
            if isinstance(s.get(k), str) and not _is_glob(s[k]) and not _refs(s[k]):
                errs.append(f"{where}: `pattern` must be a file-name glob such as '*.csv' (no path separators)")
        w = s.get("when")
        if isinstance(w, dict):
            if len(w) != 1 or next(iter(w)) not in WHEN_KEYS:
                errs.append(f"{where}: `when` must have exactly one of: {', '.join(WHEN_KEYS)}")
            else:
                (wk, wv), = w.items()
                if not isinstance(wv, WHEN_KEYS[wk]) or (wk == "equals" and len(wv) != 2):
                    errs.append(f"{where}: `when.{wk}` has the wrong form")
        # references
        vals = [v for k, v in s.items() if k not in ("id", "action", "name")]
        if isinstance(w, dict):
            vals += [x for v in w.values() for x in (v if isinstance(v, list) else [v])]
        for v in vals:
            for t in ([v] if isinstance(v, str) else [x for x in v if isinstance(x, str)] if isinstance(v, list) else []):
                if t.count("{{") != len(TEMPLATE.findall(t)) or t.count("}}") != len(TEMPLATE.findall(t)):
                    errs.append(f"{where}: malformed or unsupported template in {t!r} (only {{{{ vars.NAME }}}}, {{{{ steps.ID.KEY }}}}, {{{{ workflow.dir }}}} are allowed)")
            for ref in (_refs(v) if isinstance(v, str) else [r for x in v if isinstance(x, str) for r in _refs(x)] if isinstance(v, list) else []):
                parts = ref.split(".")
                if parts[0] == "vars" and len(parts) == 2:
                    if parts[1] not in set_vars:
                        errs.append(f"{where}: undefined variable {ref!r}")
                elif parts[0] == "steps" and len(parts) == 3:
                    if parts[1] not in ids or parts[1] == sid:
                        errs.append(f"{where}: {ref!r} refers to a step that is not defined earlier")
                elif ref == "workflow.dir":
                    pass
                else:
                    errs.append(f"{where}: invalid reference {{{{ {ref} }}}} (allowed: vars.NAME, steps.ID.KEY, workflow.dir)")
        if act == "set_var" and isinstance(s.get("name"), str):
            set_vars.add(s["name"])
    if errs:
        raise WorkflowError("workflow is invalid:\n  - " + "\n  - ".join(errs))
    return Workflow(str(doc.get("name") or "workflow"), vars_, steps, base)


# ------------------------------------------------------------------ execution
@dataclass
class Context:
    base: Path
    roots: list[Path]
    vars: dict
    steps: dict = field(default_factory=dict)
    allow_delete: bool = False
    emit: callable = print
    simulated: int = 0      # number of mutating steps merely simulated so far in a dry run

    def path(self, value) -> Path:
        s = str(value)
        if "\0" in s:
            raise ActionError("invalid path")
        p = Path(os.path.realpath(s if os.path.isabs(s) else os.path.join(self.base, s)))
        if not any(p == r or r in p.parents for r in self.roots):
            raise ActionError(f"path {s!r} resolves outside the allowed directories")
        return p

    def render(self, v):
        if isinstance(v, list):
            return [self.render(x) for x in v]
        if not isinstance(v, str):
            return v
        whole = TEMPLATE.fullmatch(v.strip())
        if whole:
            return self._lookup(whole.group(1))
        return TEMPLATE.sub(lambda m: str(self._lookup(m.group(1))), v)

    def _lookup(self, ref):
        parts = ref.split(".")
        if parts[0] == "vars":
            return self.vars[parts[1]]
        if parts[0] == "steps":
            try:
                return self.steps[parts[1]][parts[2]]
            except KeyError:
                raise MissingPath(f"{ref} is not available (step did not run or has no such output)") from None
        return str(self.base)


def _when_ok(w, ctx) -> bool:
    (k, v), = w.items()
    if k == "exists":
        return ctx.path(ctx.render(v)).exists()
    if k == "not_exists":
        return not ctx.path(ctx.render(v)).exists()
    a, b = (ctx.render(x) for x in v)
    return str(a) == str(b)


def run(wf: Workflow, dry_run=False, roots=None, allow_delete=False, log_path=None, emit=print, sleep=time.sleep) -> dict:
    roots = [Path(os.path.realpath(r)) for r in (roots or [wf.base])]
    prefixes = sorted({str(wf.base) + os.sep, os.path.realpath(wf.base) + os.sep}, key=len, reverse=True)

    raw_emit = emit

    def emit_rel(text):               # show paths relative to the workflow folder: shorter and easier to read
        for pre in prefixes:
            text = text.replace(pre, "")
        raw_emit(text)

    ctx = Context(wf.base, roots, dict(wf.vars), allow_delete=allow_delete, emit=emit_rel)
    emit = emit_rel
    results, failed, t_start = [], False, time.perf_counter()
    logf = open(log_path, "a", encoding="utf-8") if log_path else None

    def log(rec):
        if logf:
            logf.write(json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **rec}) + "\n"); logf.flush()

    log({"event": "start", "workflow": wf.name, "dry_run": dry_run})
    emit(f"{'DRY RUN: ' if dry_run else ''}workflow '{wf.name}' ({len(wf.steps)} steps)")
    try:
        for i, s in enumerate(wf.steps, 1):
            label = s.get("id") or f"step{i}"
            desc = s.get("name") or s["action"]
            if failed:
                results.append({"step": label, "status": "not run"}); continue
            try:
                if "when" in s:
                    if dry_run and ctx.simulated and next(iter(s["when"])) in ("exists", "not_exists"):
                        emit(f"[{i}/{len(wf.steps)}] {label}: unverified (dry run: condition depends on steps that were only simulated)")
                        results.append({"step": label, "status": "unverified"}); continue
                    if not _when_ok(s["when"], ctx):
                        emit(f"[{i}/{len(wf.steps)}] {label}: skipped (condition false)")
                        results.append({"step": label, "status": "skipped"}); log({"event": "step", "step": label, "status": "skipped"}); continue
                fn, mutates, spec = ACTIONS[s["action"]]
                args = {k: ctx.render(v) for k, v in s.items() if k in spec}
                for k, (t, _) in spec.items():
                    if k in args:
                        tt = t if isinstance(t, tuple) else (t,)
                        if not isinstance(args[k], tt) or (isinstance(args[k], bool) and bool not in tt):
                            raise ActionError(f"`{k}` resolved to an unexpected type ({type(args[k]).__name__})")
                if "pattern" in args and not _is_glob(args["pattern"]):
                    raise ActionError("`pattern` must be a file-name glob without path separators")
            except ActionError as e:
                if dry_run and ctx.simulated and isinstance(e, MissingPath):
                    emit(f"[{i}/{len(wf.steps)}] {label}: unverified (dry run: {e}; an earlier step was only simulated)")
                    results.append({"step": label, "status": "unverified"}); continue
                results.append({"step": label, "status": "failed", "error": str(e), "attempts": 0})
                emit(f"[{i}/{len(wf.steps)}] {label}: FAILED: {e}"); log({"event": "step", "step": label, "status": "failed", "error": str(e)})
                if s.get("on_error", "stop") == "stop":
                    failed = True
                continue
            attempts, t0, err, last_exc = 0, time.perf_counter(), None, None
            retries = 0 if dry_run and ctx.simulated else s.get("retries", 0)    # no point retrying what a dry run cannot change
            for attempt in range(retries + 1):
                attempts = attempt + 1
                try:
                    out, msg = fn(args, ctx, dry_run)
                    err = None
                    break
                except (ActionError, OSError) as e:
                    last_exc = e
                    err = f"{type(e).__name__}: {e}" if isinstance(e, OSError) else str(e)
                    if attempt < retries:
                        log({"event": "retry", "step": label, "attempt": attempts, "error": err})
                        sleep(s.get("retry_delay", 0))
            dt = time.perf_counter() - t0
            if err is not None and dry_run and ctx.simulated and isinstance(last_exc, MissingPath):
                emit(f"[{i}/{len(wf.steps)}] {label}: unverified (dry run: {err}; an earlier step was only simulated)")
                results.append({"step": label, "status": "unverified"}); continue
            if err is None:
                if dry_run and mutates:
                    ctx.simulated += 1
                if s.get("id"):
                    ctx.steps[s["id"]] = out
                emit(f"[{i}/{len(wf.steps)}] {label}: ok{' (dry run: ' + msg + ')' if dry_run else ' - ' + msg}" + (f" [{attempts} attempts]" if attempts > 1 else ""))
                results.append({"step": label, "status": "ok", "attempts": attempts, "seconds": round(dt, 4), "output": out})
                log({"event": "step", "step": label, "status": "ok", "attempts": attempts, "seconds": round(dt, 4)})
            else:
                emit(f"[{i}/{len(wf.steps)}] {label}: FAILED after {attempts} attempt(s): {err}")
                results.append({"step": label, "status": "failed", "error": err, "attempts": attempts})
                log({"event": "step", "step": label, "status": "failed", "attempts": attempts, "error": err})
                if s.get("on_error", "stop") == "stop":
                    failed = True
    finally:
        ok = not any(r["status"] == "failed" for r in results)
        log({"event": "end", "ok": ok})
        if logf:
            logf.close()
    ok = not any(r["status"] == "failed" for r in results)
    emit(f"{'OK' if ok else 'FAILED'}: {sum(r['status'] == 'ok' for r in results)} ok, {sum(r['status'] == 'failed' for r in results)} failed, "
         f"{sum(r['status'] in ('skipped', 'not run') for r in results)} skipped/not run"
         + (f", {sum(r['status'] == 'unverified' for r in results)} unverified" if dry_run else "") + f" in {time.perf_counter() - t_start:.2f}s")
    return {"ok": ok, "dry_run": dry_run, "results": results}
