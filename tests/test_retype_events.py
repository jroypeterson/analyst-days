"""Production retype dispatch: batch refusal, retired collisions and retry keys."""
from datetime import date, timedelta

import pytest
import yaml

from scripts import retire_events as mod
from src.outputs import ticktick as tt, gcal
from src.state import events_repo as repo
from src.state.schema import init_db
from tests.test_fanout_idempotent import world


@pytest.fixture
def state(tmp_path, monkeypatch, world):
    path = tmp_path / "e.db"
    conn = init_db(path)
    day = (date.today() + timedelta(days=7)).isoformat()
    eid, _, _ = repo.upsert_event(conn, repo.CandidateEvent("LLY", "Eli Lilly And Co", "investor_day", day,
        confidence=.9, date_grounded=True, sources=[repo.CandidateSource("IR_PAGE", "https://lilly.com/x")]))
    row = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    gcal.upsert_calendar_event(world.cal, conn, row)
    tt.upsert_event_task(conn, row, "L1")
    conn.close()
    monkeypatch.setattr(tt, "load_company_tags", lambda: {"LLY": ["Biopharma"]})
    health = []
    monkeypatch.setattr(mod.cli_mod.health_mod, "post_health", health.append)
    return path, day, eid, health


def saved(path, eid):
    conn = init_db(path)
    try:
        return conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    finally:
        conn.close()


def collision(path, day, status):
    conn = init_db(path)
    conn.execute("INSERT INTO events (ticker,event_type,start_date,status,first_seen_at,last_seen_at) "
                 "VALUES ('LLY','rd_day',?,?, 'x','x')", (day, status))
    conn.commit()
    conn.close()


def test_missing_member_refuses_whole_batch(state, world):
    path, day, eid, health = state
    assert mod.retype_main(path, f"LLY investor_day {day} rd_day; AVTR investor_day {day} rd_day") == 1
    assert saved(path, eid)["event_type"] == "investor_day"
    assert world.cal.items["g1"]["summary"] == "Investor Day: LLY"
    assert not health


def test_live_target_refuses_everything(state):
    path, day, eid, _ = state
    collision(path, day, "confirmed")
    assert mod.retype_main(path, f"LLY investor_day {day} rd_day") == 1
    assert saved(path, eid)["event_type"] == "investor_day"


def test_retired_target_is_preserved_and_surface_keys_rewritten(state, world):
    path, day, eid, health = state
    collision(path, day, "superseded")
    spec = f"LLY investor_day {day} rd_day"
    assert mod.retype_main(path, spec) == 0
    live = saved(path, eid)
    assert live["event_type"] == "rd_day" and live["status"] == "confirmed"
    assert live["calendar_event_id"] == "g1" and live["ticktick_task_id"] == "t1"
    assert world.cal.items["g1"]["summary"] == "R&D Day: LLY"
    assert world.cal.items["g1"]["extendedProperties"]["private"][gcal.EXT_PROP_KEY] == tt.event_key(live)
    assert world.tt.tasks["t1"]["title"] == "LLY (Eli Lilly) - R&D Day"
    assert world.tt.tasks["t1"]["content"].endswith(tt.KEY_MARKER + tt.event_key(live))
    assert health[-1].status == "ok"
    conn = init_db(path)
    retired = repo.find_event(conn, "LLY", "investor_day", day)
    assert retired["status"] == "superseded" and "retired retype collision" in retired["notes"]
    conn.close()
    assert mod.retype_main(path, spec) == 0  # exact same request is safe to replay
    assert len(world.cal.items) == len(world.tt.tasks) == 1
    assert saved(path, eid)["notes"].count("retype: " + spec) == 1


def test_dry_run_does_not_write_db_or_surfaces(state, world):
    path, day, eid, health = state
    collision(path, day, "superseded")
    before = path.read_bytes()
    assert mod.retype_main(path, f"LLY investor_day {day} rd_day", dry=True) == 0
    assert path.read_bytes() == before
    assert world.tt.tasks["t1"]["title"] == "LLY (Eli Lilly) - Investor Day"
    assert not health


def test_partial_surface_failure_keeps_state_and_retries_without_duplicates(state, world):
    path, day, eid, health = state
    spec = f"LLY investor_day {day} rd_day"
    world.tt.fail_posts_with = 503
    assert mod.retype_main(path, spec) == 0  # preserve restorable artifact
    assert saved(path, eid)["event_type"] == "rd_day"
    assert health[-1].status == "partial" and "TickTick" in " ".join(health[-1].warnings)
    world.tt.fail_posts_with = None
    assert mod.retype_main(path, spec) == 0
    assert health[-1].status == "ok" and len(world.tt.tasks) == 1
    assert "R&D Day" in world.tt.tasks["t1"]["title"]


def test_dispatch_is_exclusive_and_inputs_are_not_shell_interpolated():
    from pathlib import Path
    wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/monday.yml").read_text())
    assert wf[True]["workflow_dispatch"]["inputs"]["retype"]["default"] == ""
    steps = {s.get("id", s["name"]): s for s in wf["jobs"]["weekly"]["steps"]}
    assert "!github.event.inputs.retype" in steps["run_weekly"]["if"]
    assert "!github.event.inputs.retire" in steps["retype_only"]["if"]
    assert steps["retype_only"]["env"]["RETYPE"] == "${{ github.event.inputs.retype }}"
    assert "${{" not in steps["retype_only"]["run"]
    assert "dry_run != 'true'" in steps["Export + commit upcoming_events.json"]["if"]
