"""Regenerates examples/nightly_archive/: an inbox of synthetic CSV exports and a workflow that archives them."""
import random
from pathlib import Path

root = Path(__file__).parent / "nightly_archive"
(root / "inbox").mkdir(parents=True, exist_ok=True)
rng = random.Random(6)
for i in range(1, 9):
    (root / "inbox" / f"export_{i:02d}.csv").write_text("id,value\n" + "\n".join(f"{n},{rng.randint(1, 999)}" for n in range(1, 30)) + "\n", newline="\n")
(root / "inbox" / "notes.txt").write_text("not a csv; must stay in the inbox\n")
(root / "workflow.yaml").write_text('''name: nightly-archive
vars:
  inbox: inbox
  archive: archive
  stamp: "2025-05-12"
steps:
  - id: prepare
    action: make_dir
    path: "{{ vars.archive }}/{{ vars.stamp }}"

  - id: found
    action: count_files
    path: "{{ vars.inbox }}"
    pattern: "*.csv"

  - action: log
    message: "found {{ steps.found.count }} csv file(s) to archive"

  - id: archive_csv
    action: copy_files
    src: "{{ vars.inbox }}"
    dest: "{{ vars.archive }}/{{ vars.stamp }}"
    pattern: "*.csv"

  - id: verify
    action: assert_file_count
    path: "{{ vars.archive }}/{{ vars.stamp }}"
    pattern: "*.csv"
    at_least: 1

  - id: manifest
    action: write_text
    path: "{{ vars.archive }}/{{ vars.stamp }}/MANIFEST.txt"
    text: "archived {{ steps.archive_csv.count }} files"

  - id: wait_for_manifest
    name: retry demo
    action: assert_exists
    path: "{{ vars.archive }}/{{ vars.stamp }}/MANIFEST.txt"
    retries: 2
    retry_delay: 0.1

  - id: bundle
    action: zip_dir
    src: "{{ vars.archive }}/{{ vars.stamp }}"
    dest: "{{ vars.archive }}/{{ vars.stamp }}.zip"

  - id: checksum
    action: hash_file
    path: "{{ vars.archive }}/{{ vars.stamp }}.zip"
    when:
      exists: "{{ vars.archive }}/{{ vars.stamp }}.zip"
''', encoding="utf-8", newline="\n")
print("ok")
