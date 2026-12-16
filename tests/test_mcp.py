import asyncio
import sys

import pytest

from localflow import mcp_server as m

WF = "name: t\nsteps:\n  - action: make_dir\n    path: made\n  - action: delete_files\n    path: .\n    pattern: '*.tmp'\n    confirm: true\n"


@pytest.fixture
def allowed(tmp_path):
    m.ALLOWED[:] = [tmp_path.resolve()]
    yield tmp_path
    m.ALLOWED.clear()


def test_defaults_are_safe(allowed):
    f = allowed / "w.yaml"; f.write_text(WF)
    (allowed / "a.tmp").write_text("x")
    r = m.run_workflow(str(f))                                   # dry_run defaults to True
    assert r["dry_run"] and r["ok"] and not (allowed / "made").exists() and (allowed / "a.tmp").exists()
    r = m.run_workflow(str(f), dry_run=False)                    # real run, but deletion not allowed
    assert not r["ok"] and (allowed / "made").is_dir() and (allowed / "a.tmp").exists()
    r = m.run_workflow(str(f), dry_run=False, allow_delete=True)
    assert r["ok"] and not (allowed / "a.tmp").exists()


def test_validate_and_list(allowed):
    f = allowed / "w.yaml"; f.write_text(WF)
    assert m.validate_workflow(str(f))["steps"] == 2
    f.write_text("steps:\n  - action: shell\n")
    with pytest.raises(Exception, match="unknown action"):
        m.validate_workflow(str(f))
    assert {a["action"] for a in m.list_actions()} == set(m.core.ACTIONS) and "shell" not in {a["action"] for a in m.list_actions()}


def test_outside_allowed_directories_refused(allowed, tmp_path_factory):
    other = tmp_path_factory.mktemp("other"); (other / "w.yaml").write_text(WF)
    for fn in (m.validate_workflow, m.run_workflow):
        with pytest.raises(PermissionError):
            fn(str(other / "w.yaml"))
    assert not (other / "made").exists()


def test_real_run_confined_to_workflow_folder(allowed):
    sub = allowed / "proj"; sub.mkdir()
    (sub / "w.yaml").write_text("steps:\n  - action: write_text\n    path: ../escape.txt\n    text: x\n")
    r = m.run_workflow(str(sub / "w.yaml"), dry_run=False)
    assert not r["ok"] and not (allowed / "escape.txt").exists()


def test_stdio_handshake(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "localflow.mcp_server", "--allow", str(tmp_path)])
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return {t.name for t in (await s.list_tools()).tools}

    assert asyncio.run(run()) == {"list_actions", "validate_workflow", "run_workflow"}


def test_tool_errors_carry_the_reason():
    """mcp 2.x reports only 'Error executing tool X' unless the failure is a ToolError; _safe keeps the real reason visible to clients."""
    import pytest
    from localflow.mcp_server import _safe

    def boom():
        raise PermissionError("/data is outside the authorized directories")
    with pytest.raises(Exception, match="PermissionError: /data is outside the authorized directories"):
        _safe(boom)()
    assert _safe(lambda: 5)() == 5
