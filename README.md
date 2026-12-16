# LocalFlow — Safe YAML Workflow Runner

[![CI](https://github.com/wafaa0FA/localflow-yaml-workflow-runner/actions/workflows/ci.yml/badge.svg)](https://github.com/wafaa0FA/localflow-yaml-workflow-runner/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

Describe a file-handling routine in YAML, preview it with a dry run, then run it with validation, retries, conditions and a JSON-lines log. Workflows can only use **14 predefined actions**; there is no shell, no code evaluation and no network, and every path is confined to the workflow's folder (or folders you allow explicitly).

![demo](docs/demo.png)
*Screenshot rendered from the real captured output of `python -m localflow demo`: dry run, real run, a refused path escape and a rejected `shell` action.*

## Install and run
```bash
git clone https://github.com/wafaa0FA/localflow-yaml-workflow-runner.git && cd localflow-yaml-workflow-runner
python -m pip install -e .
python -m localflow demo
```
```bash
localflow actions                       # list what a workflow can do
localflow validate workflow.yaml
localflow run workflow.yaml --dry-run   # preview, nothing is changed
localflow run workflow.yaml --log run.jsonl
localflow run workflow.yaml --allow-delete   # needed for delete_files
```
Exit codes: 0 success, 1 a step failed, 2 invalid workflow.

## A workflow
```yaml
name: nightly-archive
vars: {inbox: inbox, archive: archive}
steps:
  - id: found
    action: count_files
    path: "{{ vars.inbox }}"
    pattern: "*.csv"
  - id: copy
    action: copy_files
    src: "{{ vars.inbox }}"
    dest: "{{ vars.archive }}"
    pattern: "*.csv"
    retries: 2
    retry_delay: 1
  - action: write_text
    path: "{{ vars.archive }}/MANIFEST.txt"
    text: "archived {{ steps.copy.count }} files"
    when: {not_exists: "{{ vars.archive }}/MANIFEST.txt"}
```
Step keys: `id`, `name`, `retries` (0-5), `retry_delay` (0-60 s), `on_error` (`stop` default, or `continue`), `when` (`exists`, `not_exists`, or `equals: [a, b]`). Values may use `{{ vars.NAME }}`, `{{ steps.ID.KEY }}` (output of an earlier step) and `{{ workflow.dir }}`: plain substitution, never evaluated.

Actions: `make_dir`, `copy_files`, `move_files`, `delete_files`, `write_text`, `append_text`, `zip_dir`, `hash_file`, `count_files`, `assert_exists`, `assert_file_count`, `set_var`, `log`, `sleep`. Run `localflow actions` for each action's keys.

## Safety model
- **Closed action set.** Unknown actions, unknown keys, wrong types, undefined variables, forward step references, malformed templates and out-of-range retries are all rejected **before any step runs**, with every problem listed. YAML is parsed with `safe_load`.
- **Path confinement.** Paths are resolved (symlinks followed) and must stay inside the workflow folder or a `--root` you pass.
- **Destructive steps need two switches:** `confirm: true` in the step and `--allow-delete` on the command line. Copy/move/write/zip never overwrite unless `overwrite: true`.
- **Dry run** never writes. Where a later step depends on something an earlier step would have created, it is reported as `unverified` instead of passing or failing falsely.

```mermaid
flowchart LR
  Y[workflow.yaml] --> V[safe_load + validate whole file]
  V -->|invalid| E[errors, exit 2]
  V --> R[runner: render templates, check conditions]
  R --> P{path inside allowed roots?}
  P -->|no| F[step fails]
  P -->|yes| A[predefined action] --> T[retry / on_error] --> L[console + JSONL log]
```

## Optional MCP server (stdio)
```bash
pip install -e ".[mcp]"
localflow-mcp --allow ~/projects
```
Tools: `list_actions`, `validate_workflow`, `run_workflow`. `run_workflow` defaults to `dry_run=true`; a real run is confined to the workflow's own folder (which must be inside an allowed directory), and deletion also requires `allow_delete=true`. No API keys.

### MCP client configuration
Install the package with its MCP extra into the Python your client will use (`python -m pip install -e ".[mcp]"`), then register the server. `python -m localflow.mcp_server` works on Windows, macOS and Linux without relying on PATH.

**Claude Desktop** (`claude_desktop_config.json`):
```json
{
  "mcpServers": {
    "localflow": {
      "command": "python",
      "args": ["-m", "localflow.mcp_server", "--allow", "/path/to/folder"]
    }
  }
}
```
**Claude Code:** `claude mcp add localflow -- python -m localflow.mcp_server --allow /path/to/folder`

Any other stdio MCP client takes the same command and arguments. Use an absolute path to the right interpreter (for example your virtual environment's `python`) if `python` is not the one with LocalFlow installed. `--allow` may be repeated; `LOCALFLOW_ALLOWED_DIRS` (path-separator list) is an alternative. With no allowed directory the server refuses every path.

**What was verified** (real stdio sessions, see `tests/test_mcp.py`): the server starts, tools are discovered, tools return structured results on the bundled sample data, paths outside the allowed directories are refused with a readable reason and no side effect. `run_workflow` is a dry run by default; real runs are confined to the workflow's own folder, and `delete_files` additionally needs `allow_delete=true` plus `confirm: true` in the step.

## Limitations
- Linear workflows only: no loops, parallelism, or branching beyond per-step `when`.
- Local filesystem actions only; no scheduling (use cron / Task Scheduler to start it) and no remote or process actions by design.
- Dry runs cannot verify steps that depend on simulated changes (reported as `unverified`).
- `copy_files`/`move_files` preserve relative paths but not every OS-level attribute; no rollback of completed steps if a later one fails.
- The symlink-escape test is skipped on systems where creating symlinks needs elevated rights (it was skipped on the Windows machine used for development).
- Windows drive-letter paths (`C:/...`) are only treated as absolute (and refused) on Windows; on Linux/macOS they are ordinary relative names inside the allowed folder.

## Platform support
GitHub Actions installs the package, runs the test suite and runs the demo on **Ubuntu, Windows and macOS** with **Python 3.10, 3.12 and 3.13** (9 jobs) on every push; all 9 jobs passed on the commit that added this section (Ubuntu 46 passed / 1 skipped, Windows 47 passed, macOS 46 passed / 1 skipped). The CI badge at the top shows the current status. Other Python versions and operating-system releases were not tested. One test (Windows drive-letter paths) applies only on Windows and is skipped on Linux and macOS.

## Tests and benchmark
```bash
python -m pip install -e ".[dev]"     # test dependencies (pytest, mcp)
python -m pytest -q            # 45 tests (+1 skipped on Windows)
python benchmarks/bench.py --write
```
See [BENCHMARK_RESULTS.md](BENCHMARK_RESULTS.md): 3,000 generated workflows classified correctly (including 1,500 with planted defects, 12 kinds), 3,000 hostile paths refused, and the overhead versus a plain copy loop (about 1.4x).

License: MIT
