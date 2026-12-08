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
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import cli as cli_mod  # noqa: E402
from src.state.events_repo import EVENT_TYPE_THRESHOLDS, PUSHABLE_EVENT_TYPES, find_event  # noqa: E402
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

    if os.environ.get("RETYPE", "").strip():
        if os.environ.get("RETIRE", "").strip():
            print("::error::RETIRE and RETYPE are mutually exclusive; nothing changed")
            return 1
        return retype_main(a.db, os.environ["RETYPE"],
                           os.environ.get("DRY_RUN", "").lower() == "true")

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


def parse_retypes(raw: str) -> list[tuple[str, str, str, str]]:
    specs = []
    for part in raw.split(";"):
        if not part.strip():
            continue
        bits = part.split()
        if len(bits) != 4:
            raise ValueError("expected 'TICKER old_type YYYY-MM-DD new_type'")
        ticker, old, day, new = bits
        if old not in PUSHABLE_EVENT_TYPES or new not in PUSHABLE_EVENT_TYPES or old == new:
            raise ValueError(f"invalid marquee retype: {part}")
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError(f"invalid date: {day}")
        specs.append((ticker.upper(), old, day, new))
    if not specs or len({(s[0], s[2]) for s in specs}) != len(specs):
        raise ValueError("empty RETYPE or multiple retypes for the same ticker/date")
    return specs


def _retype_marker(spec) -> str:
    return "retype: " + " ".join(spec)


def plan_retypes(conn, specs):
    """Validate the entire batch before either DB or external mutations."""
    planned = []
    for spec in specs:
        ticker, old, day, new = spec
        row = find_event(conn, ticker, old, day)
        target = find_event(conn, ticker, new, day)
        marker = _retype_marker(spec)
        # A previous dispatch may have changed the row but failed on a surface.
        replay = target is not None and marker in (target["notes"] or "").splitlines()
        if replay and target["status"] not in ("cancelled", "superseded", "historical"):
            if row is not None and row["status"] not in ("cancelled", "superseded"):
                raise ValueError(f"live rows exist under both retype keys for {ticker} {day}; nothing retyped")
            old_row = dict(target)
            old_row["event_type"] = old
            planned.append((spec, old_row, None, True))
            continue
        if row is None or row["status"] in ("cancelled", "superseded", "historical"):
            raise ValueError(f"no live event {' '.join(spec[:3])}; nothing retyped")
        if target is not None and target["status"] not in ("cancelled", "superseded"):
            raise ValueError(f"live target exists for {ticker} {new} {day}; nothing retyped")
        planned.append((spec, dict(row), dict(target) if target is not None else None, False))
    return planned


def retype_main(db_path, raw, dry=False) -> int:
    import sqlite3
    started = datetime.now(timezone.utc)
    if not Path(db_path).exists():
        print(f"::error::no database at {db_path}")
        return 1
    # Dry-run must not even migrate/write the database.
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + ("?mode=ro" if dry else "?mode=rw"), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        try:
            planned = plan_retypes(conn, parse_retypes(raw))
        except ValueError as exc:
            print(f"::error::{exc}")
            return 1
        for spec, old_row, collision, replay in planned:
            print(f"{'[dry-run] ' if dry else ''}{'retry' if replay else 'retype'} {' '.join(spec)}; "
                  "rewrite existing Calendar/TickTick titles and keys")
            if collision:
                print(f"  retired row {collision['id']} keeps its status, sources and date; "
                      f"swap its type to {spec[1]} to free the unique key (recorded in notes)")
        if dry:
            return 0
        # The retired collision is retained, not deleted. Swap its old identity in
        # one transaction, recording exactly what happened on both rows.
        with conn:
            for spec, old_row, collision, replay in planned:
                if replay:
                    continue
                marker = _retype_marker(spec)
                if collision:
                    conn.execute("UPDATE events SET event_type=? WHERE id=?",
                                 (f"_retype_{collision['id']}", collision["id"]))
                conn.execute("UPDATE events SET event_type=?, notes=TRIM(COALESCE(notes || char(10), '') || ?) WHERE id=?",
                             (spec[3], marker, old_row["id"]))
                if collision:
                    note = f"retired retype collision: {spec[3]} -> {spec[1]}; live row {old_row['id']} now {spec[3]}"
                    conn.execute("UPDATE events SET event_type=?, notes=TRIM(COALESCE(notes || char(10), '') || ?) WHERE id=?",
                                 (spec[1], note, collision["id"]))
        warnings = []
        service = None
        list_id, tasks, tags = None, None, {}
        try:
            service = cli_mod.gcal_out.get_service()
        except Exception as exc:
            warnings.append(f"retype Calendar auth: {exc}")
        try:
            list_id = cli_mod.ticktick_out.find_or_create_list()
            tasks = cli_mod.ticktick_out.list_open_tasks(list_id)
        except Exception as exc:
            warnings.append(f"retype TickTick lookup: {exc}")
        try:
            tags = cli_mod.ticktick_out.load_company_tags()
        except Exception as exc:
            warnings.append(f"retype TickTick sector metadata: {exc}")
        for spec, old_row, _, _ in planned:
            row = conn.execute("SELECT * FROM events WHERE id=?", (old_row["id"],)).fetchone()
            for channel, available, rewrite in (
                ("Calendar", service is not None,
                 lambda: cli_mod.gcal_out.rewrite_event_type(service, conn, old_row, row)),
                ("TickTick", tasks is not None,
                 lambda: cli_mod.ticktick_out.rewrite_event_type(conn, old_row, row, list_id, tasks,
                                                                 tags.get(row["ticker"], ())))):
                if not available:
                    continue
                try:
                    rewrite()
                except Exception as exc:
                    warnings.append(f"retype {channel} {' '.join(spec)}: {exc}; repeat this dispatch")
        for warning in warnings:
            print(f"::warning::{warning}")
        # Keep this a successful DB-saving run on partial surface failure: only
        # successful artifacts are restored. The explicit retry is idempotent.
        hb = cli_mod.health_mod.Heartbeat(
            status="partial" if warnings else "ok", cycle=f"{started.date()} retype",
            start_time=started, end_time=datetime.now(timezone.utc),
            next_expected="next Monday weekly run", counters=[f"{len(planned)} events retyped"],
            warnings=warnings, run_link=cli_mod.health_mod.run_link_from_env())
        try:
            cli_mod.health_mod.post_health(hb)
        except Exception as exc:
            print(f"::warning::retype heartbeat failed: {exc}; DB changes retained")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
