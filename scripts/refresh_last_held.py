"""Rewrite the `- Last held:` line of the open TickTick tasks from the committed history.

    python scripts/refresh_last_held.py [--dry-run]

The weekly GitHub job writes this line from its database plus the committed history
files. After `import_event_history.py` deepens the history, this applies it at once
instead of waiting for Monday. It reads the same files with an EMPTY database, so it
never replaces a line with one that names an OLDER last date (a prior event known
only to the production database must not be lost).
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import event_materials as em  # noqa: E402
from src.outputs import ticktick as tt  # noqa: E402

_LINE = re.compile(r"^- Last held:.*$", re.M)
_DATE = re.compile(r"^- Last held: (\d{4}-\d\d-\d\d)")


def new_line(ev: dict, conn: sqlite3.Connection) -> str:
    row = {"id": -1, "ticker": ev["ticker"], "start_date": ev["start"], "event_type": ev["event_type"]}
    return tt._last_held_line(row, tt.prior_events(conn, row))


def replacement(content: str, line: str) -> str | None:
    """The content with its Last held line replaced, or None when nothing should change."""
    old = _LINE.search(content.replace("\\(", "(").replace("\\)", ")"))
    had = _LINE.search(content)
    if not had or not old or old.group(0) == line:
        return None
    was, now = _DATE.match(old.group(0)), _DATE.match(line)
    if was and (not now or now.group(1) < was.group(1)):
        return None                              # never trade a known date for an older one or none
    return content[:had.start()] + line + content[had.end():]


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    os.environ.setdefault("COVERAGE_MANAGER_PATH", str(ROOT.parent / "Coverage Manager"))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE events (id INTEGER, ticker TEXT, start_date TEXT, event_type TEXT, status TEXT)")
    changed = 0
    for task in em._open_tasks():
        ev = em.parse_task(task)
        if ev is None:
            continue
        line = new_line(ev, conn)
        content = replacement(task.get("content") or "", line)
        if content is None:
            continue
        changed += 1
        print(f"{ev['start']} {ev['ticker']:7} {line}")
        if not args.dry_run:
            body = dict(task, content=content)
            resp = requests.post(f"{tt.API_BASE}/task/{task['id']}", headers=tt._headers(), json=body, timeout=15)
            tt._check(resp, f"update task {task['id']}")
    print(f"{changed} task(s) {'would change' if args.dry_run else 'updated'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
