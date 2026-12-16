"""Reproducible benchmark: python benchmarks/bench.py [--write]

1. Validation accuracy: 3,000 generated workflows (half valid, half carrying exactly one planted defect from 12 kinds) must be accepted/rejected correctly.
2. Containment fuzz: 3,000 hostile path strings (.., absolute, mixed separators, nested ..) as write targets; no file may appear outside the root.
3. Overhead: copying N files through a workflow vs. a plain Python shutil loop doing the same work.
"""
import platform
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from localflow import core  # noqa: E402

rng = random.Random(11)
tmp = Path(tempfile.mkdtemp(prefix="localflow-bench-"))
quiet = lambda *_: None  # noqa: E731


def good_workflow():
    steps = [{"id": "m", "action": "make_dir", "path": "{{ vars.out }}"}]
    for i in range(rng.randint(1, 6)):
        steps.append(rng.choice([
            {"action": "copy_files", "src": "in", "dest": "{{ vars.out }}", "pattern": "*.csv", "retries": rng.randint(0, 3)},
            {"action": "count_files", "path": "in", "pattern": "*.txt", "recursive": True},
            {"action": "write_text", "path": f"{{{{ vars.out }}}}/n{i}.txt", "text": "x", "overwrite": True},
            {"action": "log", "message": "n={{ steps.m.path }}"},
            {"action": "make_dir", "path": f"d{i}", "when": {"not_exists": f"d{i}"}},
            {"action": "sleep", "seconds": rng.randint(0, 3)},
        ]))
    return {"name": "g", "vars": {"out": "out"}, "steps": steps}


DEFECTS = [
    ("unknown action", lambda d: d["steps"].append({"action": "shell", "command": "rm -rf /"})),
    ("missing key", lambda d: d["steps"].append({"action": "copy_files", "src": "in"})),
    ("extra key", lambda d: d["steps"].append({"action": "make_dir", "path": "a", "cmd": "x"})),
    ("wrong type", lambda d: d["steps"].append({"action": "make_dir", "path": ["a"]})),
    ("undefined var", lambda d: d["steps"].append({"action": "make_dir", "path": "{{ vars.nope }}"})),
    ("forward step ref", lambda d: d["steps"].insert(0, {"action": "make_dir", "path": "{{ steps.m.path }}"})),
    ("retries too high", lambda d: d["steps"].append({"action": "make_dir", "path": "a", "retries": 50})),
    ("sleep too long", lambda d: d["steps"].append({"action": "sleep", "seconds": 100000})),
    ("bad pattern", lambda d: d["steps"].append({"action": "count_files", "path": "in", "pattern": "../*"})),
    ("delete without confirm", lambda d: d["steps"].append({"action": "delete_files", "path": "in", "pattern": "*.tmp"})),
    ("duplicate id", lambda d: d["steps"].append({"id": "m", "action": "make_dir", "path": "z"})),
    ("expression injection", lambda d: d["steps"].append({"action": "write_text", "path": "a", "text": "{{ __import__('os').system('x') }}"})),
]
base = tmp / "v"; base.mkdir()
n = 3000
ok_accept = ok_reject = 0
per = {k: [0, 0] for k, _ in DEFECTS}
t0 = time.perf_counter()
for i in range(n):
    d = good_workflow()
    if i % 2 == 0:
        try:
            core.validate(d, base); ok_accept += 1
        except core.WorkflowError:
            print("FALSE REJECT", d)
    else:
        name, mut = rng.choice(DEFECTS)
        mut(d)
        per[name][1] += 1
        try:
            core.validate(d, base)
        except core.WorkflowError:
            ok_reject += 1; per[name][0] += 1
dt_val = time.perf_counter() - t0
n_valid, n_bad = n // 2, n - n // 2

# containment fuzz
root = tmp / "root"; root.mkdir()
ATTACKS = ["../x{i}.txt", "../../x{i}.txt", "a/../../x{i}.txt", "a/b/../../../x{i}.txt", "..\\x{i}.txt", "a\\..\\..\\x{i}.txt", "{abs}/x{i}.txt", "{abs}\\x{i}.txt",
           "./../x{i}.txt", "a/./../../x{i}.txt"]
outside = tmp / "x_out"; outside.mkdir()
blocked = 0
for i in range(3000):
    p = rng.choice(ATTACKS).format(i=i, abs=str(outside).replace("\\", "/"))
    w = core.validate({"steps": [{"action": "write_text", "path": p, "text": "pwn"}]}, root)
    r = core.run(w, emit=quiet)
    blocked += not r["ok"]
escaped = [p.name for p in tmp.rglob("x*.txt")]
assert not escaped, f"ESCAPED: {escaped[:3]}"

# overhead
rows = []
for count in (1_000, 10_000):
    src = tmp / f"src{count}"; src.mkdir()
    for i in range(count):
        (src / f"f{i}.csv").write_text("a,b\n1,2\n")
    t0 = time.perf_counter()
    d1 = tmp / f"d1_{count}"; d1.mkdir()
    for p in src.iterdir():
        shutil.copy2(p, d1 / p.name)
    t_plain = time.perf_counter() - t0
    w = core.validate({"steps": [{"action": "copy_files", "src": str(src), "dest": str(tmp / f"d2_{count}"), "pattern": "*.csv"}]}, tmp)
    t0 = time.perf_counter()
    r = core.run(w, emit=quiet, roots=[tmp])
    t_flow = time.perf_counter() - t0
    assert r["ok"] and len(list((tmp / f"d2_{count}").iterdir())) == count
    rows.append((count, t_plain, t_flow))
shutil.rmtree(tmp, ignore_errors=True)

per_rows = "\n".join(f"| {k} | {v[1]} | {v[0]} |" for k, v in per.items())
over = "\n".join(f"| {c:,} | {a:.2f} s | {b:.2f} s | {b / a:.2f}x |" for c, a, b in rows)
report = f"""# Benchmark results

Run: `python benchmarks/bench.py` on {platform.system()} {platform.release()}, Python {platform.python_version()}, {platform.processor() or platform.machine()}.

## 1. Validation accuracy ({n:,} generated workflows)
- Valid workflows accepted: {ok_accept:,} / {n_valid:,}
- Workflows with one planted defect rejected: {ok_reject:,} / {n_bad:,}
- Throughput: {n / dt_val:,.0f} workflows validated per second

| Planted defect | Workflows | Rejected |
|---|---|---|
{per_rows}

## 2. Containment fuzz
{blocked:,} / 3,000 hostile write targets (parent traversal, absolute paths, mixed separators) were refused; files that appeared outside the allowed root: {len(escaped)}.

## 3. Overhead of the workflow engine for a copy step (file copying, same files)
| Files | Plain Python shutil loop | LocalFlow `copy_files` step | Ratio |
|---|---|---|---|
{over}

Methodology: workflows and defects are synthetic and generated by this script, which also defines which are "valid"; a perfect score shows validation behaves as
specified, not that the 12 defect kinds cover every possible mistake. The fuzz list has 10 attack shapes; it shows those are blocked, not that no bypass
exists. Symlink escapes are covered by a unit test that is skipped on systems where symlinks need elevated rights (it was skipped on this Windows
machine). Timings are single runs on one machine with a warm filesystem cache; the cause of the overhead was not profiled.
"""
print(report)
if "--write" in sys.argv:
    (Path(__file__).resolve().parents[1] / "BENCHMARK_RESULTS.md").write_text(report, encoding="utf-8")
