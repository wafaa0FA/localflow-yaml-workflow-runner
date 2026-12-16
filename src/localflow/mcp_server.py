"""Optional MCP server (stdio): pip install "localflow[mcp]"; run `localflow-mcp --allow DIR`.

validate_workflow and list_actions are read-only. run_workflow defaults to dry_run=true; a real run is confined to the workflow's own folder,
which must be inside an allowed directory. Deleting files needs BOTH `confirm: true` in the step and allow_delete=true in the call.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import core

ALLOWED: list[Path] = []


def _check(path: str) -> Path:
    p = Path(path).resolve()
    if not ALLOWED:
        raise ValueError("no allowed directories configured (use --allow)")
    if not any(p == r or r in p.parents for r in ALLOWED):
        raise PermissionError(f"{p} is outside the authorized directories")
    return p


def list_actions() -> list[dict]:
    """The complete set of actions a workflow may use (there is no shell or code execution)."""
    return [{"action": n, "modifies_files": m, "keys": {k: {"required": r} for k, (_, r) in spec.items()}} for n, (_, m, spec) in sorted(core.ACTIONS.items())]


def validate_workflow(workflow_path: str) -> dict:
    """Validate a workflow file; returns ok + step count, or raises with every problem listed."""
    wf = core.load(_check(workflow_path))
    return {"ok": True, "name": wf.name, "steps": len(wf.steps)}


def run_workflow(workflow_path: str, dry_run: bool = True, allow_delete: bool = False) -> dict:
    """Run a workflow. dry_run=true (default) changes nothing. Real runs are confined to the workflow's folder."""
    p = _check(workflow_path)
    lines: list[str] = []
    wf = core.load(p)
    res = core.run(wf, dry_run, [p.parent], allow_delete, None, emit=lines.append)
    return {"ok": res["ok"], "dry_run": dry_run, "log": lines[-200:],
            "steps": [{k: v for k, v in r.items() if k != "output"} for r in res["results"]]}


def _safe(fn):
    """Report the real reason a tool failed (e.g. 'outside the authorized directories') instead of a generic error."""
    import functools
    try:
        from mcp.server.fastmcp.exceptions import ToolError
    except ImportError:
        from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:  # noqa: BLE001 - deliberately broad: every failure becomes a readable tool error
            raise ToolError(f"{type(e).__name__}: {e}") from None
    return wrapper


def main() -> None:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        from mcp.server.mcpserver import MCPServer as FastMCP
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow", action="append", default=[])
    a = ap.parse_args()
    env = [x for x in os.environ.get("LOCALFLOW_ALLOWED_DIRS", "").split(os.pathsep) if x]
    ALLOWED[:] = [Path(x).resolve() for x in a.allow + env]
    mcp = FastMCP("localflow")
    for fn in (list_actions, validate_workflow, run_workflow):
        mcp.tool()(_safe(fn))
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
