"""scripts/retire_events.py -- the only way to retire an event in the production DB.

The production database is a GitHub Actions artifact, so retirement runs inside
monday.yml on a dispatch with the `retire` input. Calendar and TickTick are
faked here; nothing in this file can reach either.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from scripts import retire_events as mod  # noqa: E402
from src import cli as cli_mod  # noqa: E402
from src.state.events_repo import CandidateEvent, CandidateSource, find_event  # noqa: E402
from src.state.schema import init_db  # noqa: E402


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "events.db"
    conn = init_db(path)
    for ticker, etype, day in (("LLY", "rd_day", "2026-12-07"),
                               ("LLY", "investor_day", "2026-12-07"),
                               ("TAK", "capital_markets_day", "2026-12-11")):
        # Written directly: these are the duplicate pairs upsert_event no longer creates.
        conn.execute(
            "INSERT INTO events (ticker, event_type, start_date, status, confidence, "
            "first_seen_at, last_seen_at, calendar_event_id, ticktick_task_id) "
            "VALUES (?, ?, ?, 'confirmed', 0.9, 'x', 'x', ?, ?)",
            (ticker, etype, day, f"g-{ticker}-{etype}", f"t-{ticker}-{etype}"))
    conn.commit(); conn.close()

    deleted = {"cal": [], "tt": []}

    def fake_delete_cal(service, conn, event_id):
        row = conn.execute("SELECT calendar_event_id FROM events WHERE id = ?",
                           (event_id,)).fetchone()
        deleted["cal"].append(row[0])
        conn.execute("UPDATE events SET calendar_event_id = NULL WHERE id = ?", (event_id,))
        conn.commit()
        return True

    monkeypatch.setattr(cli_mod.gcal_out, "get_service", lambda: object())
    monkeypatch.setattr(cli_mod.gcal_out, "delete_calendar_event", fake_delete_cal)
    monkeypatch.setattr(cli_mod.ticktick_out, "find_or_create_list", lambda: "L1")
    monkeypatch.setattr(cli_mod.ticktick_out, "delete_task",
                        lambda lid, tid: deleted["tt"].append(tid) or True)
    for k in ("RETIRE", "RETIRE_AS", "RETIRE_REASON", "DRY_RUN"):
        monkeypatch.delenv(k, raising=False)
    return path, deleted


def _status(path, *spec):
    conn = init_db(path)
    try:
        return find_event(conn, *spec)["status"]
    finally:
        conn.close()


def test_retires_each_listed_event_and_only_those(db, monkeypatch):
    path, deleted = db
    monkeypatch.setenv("RETIRE", "lly rd_day 2026-12-07; TAK capital_markets_day 2026-12-11")
    monkeypatch.setenv("RETIRE_REASON", "duplicate")
    assert mod.main(["--db", str(path)]) == 0
    assert _status(path, "LLY", "rd_day", "2026-12-07") == "superseded"
    assert _status(path, "TAK", "capital_markets_day", "2026-12-11") == "superseded"
    assert _status(path, "LLY", "investor_day", "2026-12-07") == "confirmed"
    assert deleted["cal"] == ["g-LLY-rd_day", "g-TAK-capital_markets_day"]
    assert deleted["tt"] == ["t-LLY-rd_day", "t-TAK-capital_markets_day"]
    conn = init_db(path)
    assert "duplicate" in find_event(conn, "LLY", "rd_day", "2026-12-07")["notes"]


def test_one_unknown_event_retires_nothing(db, monkeypatch):
    path, deleted = db
    monkeypatch.setenv("RETIRE", "LLY rd_day 2026-12-07; TAK capital_markets_day 2026-12-12")
    assert mod.main(["--db", str(path)]) == 1
    assert _status(path, "LLY", "rd_day", "2026-12-07") == "confirmed"
    assert deleted == {"cal": [], "tt": []}


def test_dry_run_changes_nothing(db, monkeypatch):
    path, deleted = db
    monkeypatch.setenv("RETIRE", "LLY rd_day 2026-12-07")
    monkeypatch.setenv("DRY_RUN", "true")
    assert mod.main(["--db", str(path)]) == 0
    assert _status(path, "LLY", "rd_day", "2026-12-07") == "confirmed"
    assert deleted == {"cal": [], "tt": []}


def test_retire_as_cancelled_is_honoured_and_anything_else_refused(db, monkeypatch):
    path, _ = db
    monkeypatch.setenv("RETIRE", "LLY rd_day 2026-12-07")
    monkeypatch.setenv("RETIRE_AS", "deleted")
    assert mod.main(["--db", str(path)]) == 1
    assert _status(path, "LLY", "rd_day", "2026-12-07") == "confirmed"
    monkeypatch.setenv("RETIRE_AS", "cancelled")
    assert mod.main(["--db", str(path)]) == 0
    assert _status(path, "LLY", "rd_day", "2026-12-07") == "cancelled"


@pytest.mark.parametrize("raw", [
    "", " ; ", "LLY rd_day", "LLY rd_day 2026-12-07 extra", "LLY rd-day 2026-12-07",
    "LLY rd_day 12/07/2026", "LLY rd_day 2026-12-07; LLY rd_day 2026-12-07",
])
def test_a_malformed_request_is_refused(raw):
    with pytest.raises(ValueError):
        mod.parse_specs(raw)


def test_a_missing_database_is_an_error_not_a_fresh_one(tmp_path, monkeypatch):
    monkeypatch.setenv("RETIRE", "LLY rd_day 2026-12-07")
    path = tmp_path / "none.db"
    assert mod.main(["--db", str(path)]) == 1
    assert not path.exists()


# ------------------------------------------------------------------ workflow wiring

def _wf():
    return yaml.safe_load((REPO / ".github/workflows/monday.yml").read_text(encoding="utf-8"))


def _steps():
    return _wf()["jobs"]["weekly"]["steps"]


def test_a_scheduled_run_can_never_retire():
    inputs = _wf()[True]["workflow_dispatch"]["inputs"]
    assert inputs["retire"]["default"] == ""
    step = next(s for s in _steps() if s.get("id") == "retire_only")
    assert step["if"] == "github.event.inputs.retire"


def test_retire_and_the_weekly_run_are_mutually_exclusive():
    names = [s["name"] for s in _steps()]
    assert names.index("Require events database") < names.index("Retire event(s) only") \
        < names.index("Save events database")
    run = next(s for s in _steps() if s.get("id") == "run_weekly")
    assert run["if"] == "${{ !github.event.inputs.retire && !github.event.inputs.retype }}"
    fb = next(s for s in _steps() if s["name"] == "Health heartbeat fallback")
    assert "!github.event.inputs.retire" in fb["if"]


def test_dispatch_inputs_reach_the_shell_only_as_environment_variables():
    step = next(s for s in _steps() if s.get("id") == "retire_only")
    assert "${{" not in step["run"]
    assert step["env"]["RETIRE"] == "${{ github.event.inputs.retire }}"
    assert step["env"]["DRY_RUN"] == "${{ github.event.inputs.dry_run }}"
