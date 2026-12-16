Most small automation scripts are written once, run on a schedule, and nobody remembers what they do. I wanted something safer for routine file jobs: write the steps in YAML, preview them, then run them. So I built LocalFlow.

A workflow can only use 14 predefined actions (copy, move, zip, hash, assert, write, delete and a few more). There is no shell, no code evaluation and no network. The whole file is validated before step one runs, every path must stay inside the workflow's folder, dry-run changes nothing, and deleting needs both `confirm: true` in the step and a command-line flag. Steps support retries, conditions and on_error, and each run can write a JSON-lines log. Python and PyYAML only; the optional MCP server defaults to dry-run.

Measured on my machine (Windows 11, Python 3.13):
- 3,000 generated workflows: all 1,500 valid ones accepted, and all 1,500 with one planted defect (12 kinds, e.g. unknown action, undefined variable, expression injection) rejected
- 3,000 hostile paths (.., absolute, mixed separators) refused, 0 files created outside the root
- Copying 10,000 files through a workflow took 4.85 s against 3.53 s for a plain Python loop (about 1.4x)

Limits: linear workflows only (no loops or parallelism), no rollback if a later step fails, and the 10 attack shapes in my fuzz test do not prove there is no bypass. I developed it on Windows only, so Linux and macOS CI has not run yet.

Try it: `python -m localflow demo`

Repo: [GitHub URL placeholder]

#Python #OpenSource #Automation #YAML #DevTools
