"""The company's own events calendar as a primary source (2026-12-08).

The fixture is Avantor's real feed, saved from ir.avantorsciences.com on the day its
Investor Day was missed. Every fetch is a fake; conftest seals the real one and
points the feed map, the history file and the backfill export at an empty tmp dir.
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import cli
from src.discovery import company_sources as cs, ir_feeds, web_answers as wa
from src.discovery.classify import ExtractionResult
from src.discovery.scan_edgar_fts import FtsScanResult
from src.outputs import ticktick as tt
from src.state.schema import init_db

FIXTURE = Path(__file__).with_name("fixtures_q4_avtr_events_2026-12-08.json")
AVTR = SimpleNamespace(ticker="AVTR", company_name="Avantor, Inc.",
                       website="https://www.avantorsciences.com", cik="1722482")
FEED = {"AVTR": {"feed": "https://ir.avantorsciences.com", "platform": "q4"}}
MID_NOV = date(2026, 11, 16)


@pytest.fixture
def live_feed(monkeypatch):
    body = FIXTURE.read_bytes()
    calls = []
    monkeypatch.setattr(cs, "_get", lambda url: calls.append(url) or (body, "application/json"))
    return calls


def test_real_feed_types_and_dates_the_investor_day_three_weeks_ahead(live_feed):
    scan = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED)
    assert (scan.mapped, scan.read, scan.errors) == (1, 1, [])
    [event] = scan.strict["AVTR"]
    assert (event["event_type"], event["start"], event["end"]) == ("investor_day", "2026-12-08", "2026-12-08")
    assert event["url"].startswith("https://ir.avantorsciences.com/investors/")
    assert len(live_feed) == 1 and "Event.svc/GetEventList" in live_feed[0]
    # the 2023 day is history, and the 38 calls and conferences are neither
    assert [(h["date"], h["event_type"]) for h in scan.history["AVTR"]] == [("2023-12-08", "investor_day")]
    assert "AVTR" not in scan.loose_hits


@pytest.mark.usefixtures("before_avtr_day")
def test_feed_candidate_confirms_through_the_unchanged_gates(live_feed, tmp_path):
    conn = init_db(tmp_path / "e.db")
    [event] = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).strict["AVTR"]
    cand = cli._feed_candidate(AVTR, event)
    assert cand.date_grounded and cand.sources[0].source_type == "IR_PAGE"
    _, status, is_new = cli.upsert_event(conn, cand)
    assert (status, is_new) == ("confirmed", True)
    assert [r["ticker"] for r in cli._fanout_candidates(conn, MID_NOV.isoformat())] == ["AVTR"]


def _feed(*items):
    return json.dumps({"GetEventListResult": [
        {"Title": t, "StartDate": s, "EndDate": e, "LinkToDetailPage": "/e"} for t, s, e in items]}).encode()


def test_month_day_order_must_be_proven_by_the_feed_itself(monkeypatch, tmp_path):
    """12/08 reads as 8 December or 12 August. The real fixture proves month-first
    (it has a 12/31-style entry); a feed that never shows a day above 12 does not,
    and its investor day holds at tentative instead of confirming on a guess."""
    monkeypatch.setattr(cs, "_get", lambda u: (_feed(
        ("Avantor Investor Day", "12/08/2026 09:00:00", "12/08/2026 14:00:00"),
        ("Q3 Earnings Call", "10/05/2026 08:00:00", "10/05/2026 09:00:00")), "application/json"))
    [event] = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).strict["AVTR"]
    cand = cli._feed_candidate(AVTR, event)
    assert not event["order_proven"] and not cand.date_grounded
    conn = init_db(tmp_path / "e.db")
    assert cli.upsert_event(conn, cand)[1] == "tentative"
    assert cli._fanout_candidates(conn, MID_NOV.isoformat()) == []
    # a day-first feed is refused outright, as a named error
    monkeypatch.setattr(cs, "_get", lambda u: (_feed(
        ("Capital Markets Day", "25/02/2027 09:00:00", "25/02/2027 17:00:00")), "application/json"))
    assert "day-first" in ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).errors[0]


def test_feed_end_dates_midnight_is_one_day_and_backwards_is_refused(monkeypatch):
    monkeypatch.setattr(cs, "_get", lambda u: (_feed(
        ("Avantor Investor Day", "12/03/2026 00:00:00", "12/04/2026 00:00:00"),
        ("Call", "10/28/2026 08:00:00", "10/28/2026 09:00:00")), "application/json"))
    [event] = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).strict["AVTR"]
    assert (event["start"], event["end"]) == ("2026-12-03", "2026-12-03")
    assert not cli._feed_candidate(AVTR, event).multi_day
    monkeypatch.setattr(cs, "_get", lambda u: (_feed(
        ("Avantor Investor Day", "12/20/2026 09:00:00", "12/18/2026 09:00:00")), "application/json"))
    assert "ends before it starts" in ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).errors[0]


def _web_guess(day, status_conf=0.85):
    from src.state import events_repo as repo
    return repo.CandidateEvent("AVTR", "Avantor, Inc.", "investor_day", day, confidence=status_conf,
                               date_grounded=True,
                               sources=[repo.CandidateSource("TAVILY_HIT", "https://news.example/x", "x")])


def test_calendar_date_replaces_an_unconfirmed_guess_one_day_off(live_feed, tmp_path):
    """Review finding: the company says the 8th; a search had guessed the 9th. The
    row must confirm on the 8th, never on the 9th with the calendar's authority."""
    conn = init_db(tmp_path / "e.db")
    eid, status, _ = cli.upsert_event(conn, _web_guess("2026-12-09"), today_iso=MID_NOV.isoformat())
    assert status == "tentative"
    [event] = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).strict["AVTR"]
    eid2, status, is_new = cli.upsert_event(conn, cli._feed_candidate(AVTR, event),
                                            today_iso=MID_NOV.isoformat())
    row = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    assert (eid2, is_new, status, row["start_date"]) == (eid, False, "confirmed", "2026-12-08")
    assert "re-dated/retyped" in row["notes"]
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_calendar_date_never_lends_authority_to_a_confirmed_row_on_another_day(live_feed, tmp_path):
    from src.state import events_repo as repo
    conn = init_db(tmp_path / "e.db")
    held = _web_guess("2026-12-09", 0.6)                     # low confidence, never confirmed
    held.sources[0].source_type = "TAVILY_HIT"
    eid, status, _ = cli.upsert_event(conn, held, today_iso=MID_NOV.isoformat())
    conn.execute("UPDATE events SET status='reminded_30' WHERE id=?", (eid,))   # already fanned out
    conn.commit()
    [event] = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).strict["AVTR"]
    cli.upsert_event(conn, cli._feed_candidate(AVTR, event), today_iso=MID_NOV.isoformat())
    row = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    assert (row["start_date"], row["confidence"]) == ("2026-12-09", 0.6)
    assert not repo.event_has_authoritative_source(conn, eid)
    assert "kept as investor_day 2026-12-09" in row["notes"]


def test_a_weak_company_source_for_another_day_does_not_confirm_the_stored_day(tmp_path):
    """Stored: the 9th, grounded, 0.85, web-only (all it lacks is authority). A
    company-page source for the 8th, too weak to replace it, must not supply that."""
    from src.state import events_repo as repo
    conn = init_db(tmp_path / "e.db")
    eid, status, _ = cli.upsert_event(conn, _web_guess("2026-12-09"), today_iso="2026-11-16")
    assert status == "tentative"
    weak = repo.CandidateEvent("AVTR", "Avantor, Inc.", "investor_day", "2026-12-08", confidence=0.5,
                               date_grounded=True,
                               sources=[repo.CandidateSource("IR_PAGE", "https://ir.avantorsciences.com/e", "x")])
    _, status, _ = cli.upsert_event(conn, weak, today_iso="2026-11-16")
    row = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    assert (status, row["start_date"]) == ("tentative", "2026-12-09")
    assert repo.recompute_statuses(conn, "2026-11-16") == 0


def test_a_hold_whose_day_has_passed_is_no_longer_rechecked(tmp_path):
    from src.state import events_repo as repo
    conn = init_db(tmp_path / "e.db")
    cli.upsert_event(conn, _web_guess("2026-12-04"), today_iso="2026-11-16")
    assert [r["ticker"] for r in repo.held_marquee_events(conn, "2026-12-04")] == ["AVTR"]
    assert repo.held_marquee_events(conn, "2026-12-05") == []


def test_notes_typed_below_the_key_line_survive_a_rewrite_and_do_not_loop(monkeypatch):
    posted = []
    monkeypatch.setattr(tt.requests, "post", lambda *a, **k: posted.append(k["json"]) or SimpleNamespace(
        status_code=200, text="", json=lambda: {}))
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    key = "analyst-days key: AVTR|investor_day|2026-12-08|2026-12-08"
    task = {"id": "t1", "title": "[Investor Day] AVTR", "tags": ["mine"],
            "content": f"old body\n\n{key}\nJP: ask about VWR margins\n", "dueDate": "x"}
    new = f"- Company: Avantor, Inc.\n\n{key}"
    assert tt.write_task(task, "AVTR (Avantor) - Investor Day", new, "2026-12-08", tags=["MedTech"])
    sent = posted[0]
    assert sent["content"] == new + "\nJP: ask about VWR margins\n"
    assert sent["tags"] == ["mine", "MedTech"]
    # the task as TickTick now holds it: a second identical write is not sent
    assert not tt.write_task(dict(sent), sent["title"], new, "2026-12-08", tags=["medtech"])
    assert len(posted) == 1


def test_heartbeat_names_at_most_eight_source_failures(monkeypatch):
    """100 unread calendars must not build a Slack section over its size limit."""
    seen = []
    monkeypatch.setattr(cli.health_mod, "post_health", seen.append)
    failures = [f"T{i:03d} events feed https://ir.example{i}.com: " + "x" * 300 for i in range(100)]
    args = argparse.Namespace(dry_run=False, health_discover={
        "tickers_scanned": 369, "errors": 100, "source_failures": failures,
        "pages_unreadable": ["AAA", "BBB"]})
    cli._post_weekly_health(args, cli.datetime.now(cli.timezone.utc))
    [hb] = seen
    text = "\n".join(hb.warnings)
    assert hb.status == "partial" and "+92 more" in text and "Source failures (100)" in text
    assert "T008" not in text and "AAA, BBB" in text
    assert max(map(len, hb.warnings)) < 2000


@pytest.mark.parametrize("title,expected", [
    ("Avantor Investor Day", ("strict", "investor_day")),
    ("Analyst & Investor Day", ("strict", "investor_day")),
    ("Capital Markets Day 2027", ("strict", "capital_markets_day")),
    ("Veeva R&D Day", ("strict", "rd_day")),
    ("Edwards Lifesciences Investor Conference", ("loose", "")),
    ("Lilly Innovation Day 2026", ("loose", "")),
    ("Citi Healthcare Investor Day", ("loose", "")),          # a bank's day: never typed by code
    ("J.P. Morgan Ultimate Services Investor Conference", ("", "")),
    ("54th Nasdaq London Investor Conference", ("", "")),
    ("Q3 2026 Earnings Call", ("", "")),
])
def test_title_kinds(title, expected):
    assert cs.event_title_kind(title) == expected


def test_unreadable_or_foreign_feed_is_a_named_error_never_no_events(monkeypatch):
    def down(url):
        raise wa.FetchError("HTTP 503")
    monkeypatch.setattr(cs, "_get", down)
    scan = ir_feeds.scan_feeds([AVTR], MID_NOV, FEED)
    assert scan.read == 0 and scan.strict == {} and "AVTR events feed" in scan.errors[0]
    monkeypatch.setattr(cs, "_get", lambda url: (b'{"GetEventListResult": [{"Title": "x"}]}', "application/json"))
    assert "invalid Q4 events feed" in ir_feeds.scan_feeds([AVTR], MID_NOV, FEED).errors[0]
    # a mapped host that is not the company's own is refused before any request
    foreign = {"AVTR": {"feed": "https://ir.someone-else.example", "platform": "q4"}}
    monkeypatch.setattr(cs, "_get", lambda url: pytest.fail("fetched a foreign host"))
    assert "not this company's own" in ir_feeds.scan_feeds([AVTR], MID_NOV, foreign).errors[0]


def test_history_file_is_a_union_not_a_snapshot(tmp_path):
    path = tmp_path / "h.json"
    old = {"date": "2023-12-08", "event_type": "investor_day", "title": "t", "url": "u"}
    assert ir_feeds.merge_history({"AVTR": [old]}, path) == 1
    # next week the feed has dropped 2023 and another company failed: nothing is lost
    new = {"date": "2020-05-01", "event_type": "investor_day", "title": "t", "url": "u"}
    assert ir_feeds.merge_history({"AVTR": [new]}, path) == 1
    assert ir_feeds.merge_history({}, path) == 0
    assert [e["date"] for e in ir_feeds.load_history(path)["AVTR"]] == ["2020-05-01", "2023-12-08"]


@pytest.mark.usefixtures("before_avtr_day")
def test_discover_confirms_from_the_calendar_with_no_search_hit_and_no_filing(
        live_feed, tmp_path, monkeypatch):
    """The whole miss, end to end: nothing from search, nothing on EDGAR, classifier
    never consulted -- the company's calendar alone confirms, and history is saved."""
    monkeypatch.setattr(ir_feeds, "FEED_MAP_PATH", tmp_path / "feeds.json")
    ir_feeds.FEED_MAP_PATH.write_text(json.dumps({"schema_version": 1, "feeds": FEED}), encoding="utf-8")
    monkeypatch.setattr(cli, "load_scan_universe", lambda: [AVTR])
    monkeypatch.setattr(cli, "get_client", lambda: object())
    monkeypatch.setattr(cli.scan_edgar_fts, "scan_universe", lambda *a, **k: FtsScanResult())
    monkeypatch.setattr(cli.WebSource, "load", classmethod(lambda cls: SimpleNamespace(
        cache_problem="", cache={}, counts={"codex": 0, "perplexity": 0, "tavily": 0},
        unverified=0, hits_for=lambda *a, **k: [], fallback_warning=lambda: "")))
    monkeypatch.setattr(cli, "classify_ticker", lambda *a: pytest.fail("classifier consulted"))

    class FixedDate(date):
        @classmethod
        def today(cls):
            return MID_NOV
    monkeypatch.setattr(cli, "date", FixedDate)
    args = argparse.Namespace(db=str(tmp_path / "events.db"), dry_run=False, tickers=None,
                              limit=0, lookback=14, tavily_results=5,
                              no_gcal=True, no_ticktick=True, no_slack=True)
    monkeypatch.delenv("CI", raising=False)
    assert cli.cmd_discover(args) == 0
    row = init_db(args.db).execute("SELECT * FROM events").fetchone()
    assert (row["ticker"], row["status"], row["start_date"]) == ("AVTR", "confirmed", "2026-12-08")
    assert args.health_discover["feed_events"] == ["AVTR investor_day 2026-12-08"]
    assert args.health_discover["source_failures"] == []
    assert ir_feeds.load_history()["AVTR"][0]["date"] == "2023-12-08"


def _event(conn, start, etype="investor_day", status="confirmed", ticker="AVTR"):
    conn.execute(
        "INSERT INTO events (ticker, company_name, event_type, start_date, multi_day, "
        "date_imprecise, status, confidence, first_seen_at, last_seen_at, date_grounded) "
        "VALUES (?, 'Avantor, Inc.', ?, ?, 0, 0, ?, 0.95, 'x', 'x', 1)", (ticker, etype, start, status))
    conn.commit()
    return conn.execute("SELECT * FROM events WHERE ticker=? AND start_date=? AND event_type=?",
                        (ticker, start, etype)).fetchone()


def test_description_is_bullets_with_last_held_from_all_three_records(tmp_path, monkeypatch):
    conn = init_db(tmp_path / "e.db")
    row = _event(conn, "2026-12-08")
    _event(conn, "2026-12-07", etype="rd_day")                # same event a day off: not "prior"
    _event(conn, "2025-06-01", status="tentative")            # never confirmed: not "held"
    _event(conn, "2025-03-01", ticker="EW")                   # another company
    monkeypatch.setattr(tt, "BACKFILL_PATH", tmp_path / "b.json")
    tt.BACKFILL_PATH.write_text(json.dumps([
        {"ticker": "AVTR", "event_type": "investor_day", "start_date": "2024-12-10", "status": "historical"},
        {"ticker": "AVTR", "event_type": "investor_day", "start_date": "2025-09-01", "status": "discovered"}]),
        encoding="utf-8")
    ir_feeds.merge_history({"AVTR": [{"date": "2023-12-08", "event_type": "investor_day",
                                      "title": "t", "url": "u"}]})
    prior = tt.prior_events(conn, row)
    assert prior == [("2024-12-10", "investor_day"), ("2023-12-08", "investor_day")]
    text = tt._task_content(row, "https://ir.avantorsciences.com/e", "raw page text\nClassifier rationale: Listed.",
                            [{"source_type": "IR_PAGE", "source_url": "https://ir.avantorsciences.com/e"},
                             {"source_type": "TAVILY_HIT", "source_url": "https://example.com/x"}], prior)
    lines = text.split("\n")
    assert lines[:4] == ["- Company: Avantor, Inc.", "- Event: Investor Day", "- Date: 2026-12-08",
                         "- Confirmed by: [Company page](https://ir.avantorsciences.com/e)"]
    assert lines[4] == "- Last held: 2024-12-10 (Investor Day), 2.0 years earlier. Before that: 2023-12-08"
    assert lines[5:7] == ["- Also: https://example.com/x", "- Why: Listed."]
    assert lines[-1] == "analyst-days key: AVTR|investor_day|2026-12-08|2026-12-08"
    assert "raw page text" not in text


@pytest.mark.parametrize("ticker,name,short", [
    ("JPM", "JPMorgan Chase & Co", "JPMorgan Chase"),
    ("VEEV", "Veeva Systems Inc.", "Veeva"),
    ("IDXX", "IDEXX Laboratories Inc", "IDEXX"),
    ("BDX", "Becton Dickinson and Co", "BD"),
    ("X", "Inc.", ""),
])
def test_short_names(ticker, name, short):
    assert tt.short_company_name(ticker, name) == short


def test_no_prior_event_says_how_far_back_it_looked(tmp_path):
    conn = init_db(tmp_path / "e.db")
    row = _event(conn, "2026-12-08")
    assert tt.prior_events(conn, row) == []
    assert "- Last held: none on record (records start 2024-11" in tt._task_content(row, None, None, (), [])


def test_takeaways_written_above_the_generated_block_survive_a_rewrite(monkeypatch):
    """JP 2026-12-08: post-event takeaways sit first in the description. The weekly
    job regenerates everything from `- Company:` to the key line, and nothing else."""
    posted = []
    monkeypatch.setattr(tt.requests, "post", lambda *a, **k: posted.append(k["json"]) or SimpleNamespace(
        status_code=200, text="", json=lambda: {}))
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    key = "analyst-days key: AVTR|investor_day|2026-12-08|2026-12-08"
    head = "Takeaways (2026-12-08)\n- 3-5% organic growth from 2028\n\n"
    task = {"id": "t1", "title": "AVTR (Avantor) - Investor Day", "tags": [],
            "content": f"{head}- Company: Avantor\n- Why: old\n\n{key}\nJP note\n", "dueDate": "x"}
    new = f"- Company: Avantor, Inc.\n- Why: new\n\n{key}"
    assert tt.write_task(task, task["title"], new, "2026-12-08")
    assert posted[0]["content"] == head + new + "\nJP note\n"
    assert not tt.write_task(dict(posted[0]), task["title"], new, "2026-12-08")
