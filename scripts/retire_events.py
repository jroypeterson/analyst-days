"""Retire one or more events in the production database. Run by monday.yml.

The production `data/events.db` exists only as the `analyst-days-db` GitHub
Actions artifact, so this runs inside the Monday workflow when it is dispatched
with the `retire` input (and nothing else runs). Reads its arguments from the
environment so no dispatch input is ever interpolated into a shell line:

  RETIRE         "TICKER event_type YYYY-MM-DD"; several separated by ";"
  RETIRE_AS      superseded (default) | cancelled
  RETIRE_REASON  recorded in events.notes
  DRY_RUN        "true" -> print what would be retired, change nothing

Every spec is parsed and looked up BEFORE anything is retired: a typo in the
second of two specs must not leave the first one half done. Exit 1 if any spec
is malformed or matches no row. A Calendar entry or TickTick task id still on a
row after its retirement is a workflow warning, not a failure (see main).

Manual test: RETIRE="AAPL analyst_day 2026-09-15" DRY_RUN=true python scripts/retire_events.py --db path/to/copy.db
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import cli as cli_mod  # noqa: E402
from src.state.events_repo import EVENT_TYPE_THRESHOLDS, find_event  # noqa: E402
from src.state.schema import init_db  # noqa: E402

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STATUSES = ("superseded", "cancelled")


def parse_specs(raw: str) -> list[tuple[str, str, str]]:
    specs = []
    for part in raw.split(";"):
        part = part.strip()
        if not part:
            continue
        bits = part.split()
        if len(bits) != 3:
            raise ValueError(f"expected 'TICKER event_type YYYY-MM-DD', got {part!r}")
        ticker, etype, day = bits[0].upper(), bits[1], bits[2]
        if etype not in EVENT_TYPE_THRESHOLDS:
            raise ValueError(f"unknown event_type {etype!r} in {part!r}; "
                             f"one of {sorted(EVENT_TYPE_THRESHOLDS)}")
        if not _DATE.match(day):
            raise ValueError(f"date must be YYYY-MM-DD, got {day!r} in {part!r}")
        specs.append((ticker, etype, day))
    if not specs:
        raise ValueError("RETIRE is empty")
    if len(set(specs)) != len(specs):
        raise ValueError("the same event is listed twice")
    return specs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/events.db")
    a = ap.parse_args(argv)

    retire_as = (os.environ.get("RETIRE_AS") or "superseded").strip()
    reason = (os.environ.get("RETIRE_REASON") or "").strip() or None
    dry = (os.environ.get("DRY_RUN") or "").strip().lower() == "true"
    try:
        if retire_as not in _STATUSES:
            raise ValueError(f"RETIRE_AS must be one of {_STATUSES}, got {retire_as!r}")
        specs = parse_specs(os.environ.get("RETIRE", ""))
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    if not Path(a.db).exists():
        print(f"::error::no database at {a.db}")
        return 1

    conn = init_db(a.db)
    try:
        missing = [s for s in specs if find_event(conn, *s) is None]
    finally:
        conn.close()
    if missing:
        for s in missing:
            print(f"::error::no event {' '.join(s)} in the database; nothing was retired")
        return 1

    rc = 0
    for ticker, etype, day in specs:
        args = argparse.Namespace(
            retire=[ticker, etype, day], retire_as=retire_as, reason=reason,
            db=a.db, dry_run=dry, no_gcal=False, no_ticktick=False)
        if cli_mod.cmd_retire(args) != 0:
            rc = 1
            continue
        if dry:
            continue
        conn = init_db(a.db)
        try:
            row = find_event(conn, ticker, etype, day)
        finally:
            conn.close()
        left = [n for n, col in (("Calendar entry", "calendar_event_id"),
                                 ("TickTick task", "ticktick_task_id")) if row[col]]
        if row["status"] != retire_as:
            print(f"::error::{ticker} {etype} {day}: status is {row['status']}, "
                  f"expected {retire_as}")
            rc = 1
        if left:
            # Not exit 1: the restore takes only a successful run's database, so
            # failing here would throw the retirement away. An id is also left
            # behind when the entry was already gone. Named so a person checks.
            print(f"::warning::{ticker} {etype} {day}: retired, but the row still "
                  f"holds its {' and '.join(left)} id. Check that surface by hand.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
