"""Missed announcement regressions. All sources and output surfaces are fakes."""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import cli
from src.discovery import company_sources as cs, web_answers as wa, web_source as ws
from src.discovery.classify import ExtractedEvent, ExtractionResult
from src.discovery.scan_edgar_fts import FtsScanResult
from src.outputs import ticktick as tt
from src.state import events_repo as repo
from src.state.schema import init_db
from tests.test_fanout_idempotent import world  # shared HTTP-level fakes

AVTR = SimpleNamespace(ticker="AVTR", company_name="Avantor, Inc.",
                       website="https://www.avantorsciences.com", cik="1722482")
PDF = "https://s202.q4cdn.com/498171784/files/content_files/AVTR-Q3-2026.pdf"
PAGE = "https://ir.avantorsciences.com/investors/news-and-events/events/"
DAY = "2026-12-08"


def extracted(url=PDF, day=DAY, confidence=.85, source_type="TAVILY_HIT"):
    return ExtractedEvent(event_type="investor_day", start_date=day, confidence=confidence,
                          source_url=url, source_type=source_type, rationale="Model claim only")


def row(conn, eid):
    return conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()


@pytest.mark.usefixtures("before_avtr_day")
def test_avtr_cache_claim_survives_empty_classifier_without_grounding(tmp_path, monkeypatch):
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
        "results": {"AVTR": {"claimed_date": DAY, "claimed_type": "investor_day", "hit": {
            "ticker": "AVTR", "url": PAGE, "title": "Avantor Events", "snippet": "",
            "verified": True, "date_on_page": False}}}}), encoding="utf-8")
    monkeypatch.setattr(ws, "CACHE_PATH", cache)
    monkeypatch.setattr(cli, "load_scan_universe", lambda: [AVTR])
    monkeypatch.setattr(cli, "get_client", lambda: object())
    monkeypatch.setattr(cli.scan_edgar_fts, "scan_universe", lambda *a, **k: FtsScanResult())
    monkeypatch.setattr(cs, "read_company_sources", lambda *a: ([], ["AVTR Q4 feed HTTP 503"]))
    bundles = []
    monkeypatch.setattr(cli, "classify_ticker", lambda *a: bundles.append(a[-1]) or ExtractionResult(events=[]))
    args = argparse.Namespace(db=str(tmp_path / "events.db"), dry_run=False, tickers=None,
                              limit=0, lookback=14, tavily_results=5,
                              no_gcal=True, no_ticktick=True, no_slack=True)
    monkeypatch.delenv("CI", raising=False)
    assert cli.cmd_discover(args) == 0
    conn = init_db(args.db)
    saved = conn.execute("SELECT * FROM events").fetchone()
    assert saved["status"] == "tentative" and saved["start_date"] is None
    assert saved["imprecise_hint"] == repo.CLAIM_PREFIX + DAY
    assert not saved["date_grounded"] and cli._fanout_candidates(conn, DAY) == []
    assert args.health_discover["unverified_claims"] == ["AVTR"]
    assert args.health_discover["source_failures"] == ["AVTR Q4 feed HTTP 503"]
    assert DAY not in cli._raw_web_text(bundles[0][0])
    from src.outputs.slack import _query_radar
    assert [r["ticker"] for r in _query_radar(conn, "2026-12-01")] == ["AVTR"]
    conn.close()


def test_grounded_issuer_q4_pdf_confirms_and_pushes_requested_content(tmp_path, monkeypatch, world):
    day = (date.today() + timedelta(days=10)).isoformat()
    text = f"Investor Day {day} 9 AM ET. Register at ir.avantorsciences.com."
    event = extracted(day=day)
    cand = cli._to_candidate(AVTR, event, set(), cli._event_grounded(event, {PDF: text}), {PDF: text})
    assert cand.sources[0].source_type == "IR_PAGE"
    conn = init_db(tmp_path / "e.db")
    eid, status, _ = repo.upsert_event(conn, cand)
    assert status == "confirmed"
    monkeypatch.setattr(tt, "load_company_tags", lambda: {"AVTR": ["MedTech"]})
    summary = cli._fan_out_confirmed(conn, argparse.Namespace(no_gcal=False, no_ticktick=False, no_slack=False))
    assert summary["fanout_errors"] == 0
    task = world.tt.tasks["t1"]
    assert task["title"] == "AVTR (Avantor) - Investor Day"
    assert task["tags"] == ["MedTech"]
    lines = task["content"].splitlines()
    assert lines[:3] == ["- Company: Avantor, Inc.", "- Event: Investor Day", f"- Date: {day}"]
    assert lines[3] == f"- Confirmed by: [Company page]({PDF})"
    assert lines[4].startswith("- Last held: none on record")
    assert lines[-1] == tt.KEY_MARKER + tt.event_key(row(conn, eid))
    conn.close()


@pytest.mark.parametrize("raw", ["Other Issuer Investor Day December 8, 2026",
                                   "ADI Global Distribution Investor Day December 8, 2026", ""])
def test_shared_host_without_company_tie_remains_non_authoritative(raw):
    event = extracted(source_type="IR_PAGE")  # the model cannot override ownership
    cand = cli._to_candidate(AVTR, event, set(), True, {PDF: raw})
    assert cand.sources[0].source_type == "TAVILY_HIT"


def test_a_company_link_ties_only_its_q4_site_id():
    links = [PDF]
    assert cs.source_type(PDF.replace("s202", "s203"), AVTR, company_links=links) == "IR_PAGE"
    assert cs.source_type(PDF.replace("498171784", "788244549"), AVTR,
                          company_links=links) == "TAVILY_HIT"
    assert cs.source_type("https://ir.avantorsciences.com.evil.example/x", AVTR) == "TAVILY_HIT"


def test_q4_feed_grounds_publisher_dates_and_rejects_unknown_payload(monkeypatch):
    # Field names are Q4's real ones (see tests/test_ir_feeds.py for the live fixture).
    calls = []
    payload = {"GetEventListResult": [{"EventId": 1132, "Title": "Avantor Investor Day",
        "StartDate": "12/08/2026 09:00:00", "EndDate": "12/08/2026 14:00:00", "TimeZone": "ET",
        "LinkToDetailPage": "/events/investor-day", "Body": "<p>Management presentations</p>"}]}
    monkeypatch.setattr(cs, "_get", lambda u: calls.append(u) or (json.dumps(payload).encode(), "application/json"))
    hits = cs.q4_feed(PAGE, AVTR)
    assert "eventSelection=3" in calls[0] and "pageSize=-1" in calls[0]
    assert cli._event_grounded(extracted(hits[0]["url"]), {hits[0]["url"]: hits[0]["source_text"]})
    monkeypatch.setattr(cs, "_get", lambda u: (b'{"error":"not a feed"}', "application/json"))
    with pytest.raises(wa.FetchError, match="invalid Q4"):
        cs.q4_feed(PAGE, AVTR)


def test_script_only_q4_page_reads_feed_and_names_html_failure(monkeypatch):
    payload = {"GetEventListResult": [
        {"Title": "Avantor Investor Day", "StartDate": "12/08/2026 09:00:00",
         "LinkToDetailPage": "/event"},
        {"Title": "Q3 2026 Earnings Call", "StartDate": "10/28/2026 08:00:00",
         "LinkToDetailPage": "/call"}]}
    def get(url):
        if "Event.svc" in url:
            return json.dumps(payload).encode(), "application/json"
        return b'<script src="https://s202.q4cdn.com/498171784/site.js"></script>', "text/html"
    monkeypatch.setattr(cs, "_get", get)
    hits, errors = cs.read_company_sources(AVTR, [PAGE], DAY)
    assert any("12/08/2026" in h["snippet"] for h in hits)
    # an earnings call on the same calendar is not handed to the classifier
    assert not any("Earnings Call" in h["title"] for h in hits)
    assert errors and all("AVTR" in e for e in errors)


def test_platform_fetch_sealed_by_default():
    with pytest.raises(AssertionError, match="live company page / Q4 feed"):
        cs.q4_feed(PAGE, AVTR)


def test_source_refresh_preserves_old_evidence_and_promotes_same_url(tmp_path):
    conn = init_db(tmp_path / "e.db")
    event = extracted()
    weak = cli._to_candidate(AVTR, event, set(), True, {PDF: "Investor Day December 8, 2026"})
    eid, status, _ = repo.upsert_event(conn, weak, today_iso="2026-11-01")
    assert status == "tentative"
    raw = "Avantor Investor Day December 8, 2026"
    strong = cli._to_candidate(AVTR, event, set(), True, {PDF: raw})
    assert repo.upsert_event(conn, strong, today_iso="2026-11-02")[1] == "confirmed"
    sources = repo.event_sources(conn, eid)
    assert len(sources) == 1 and sources[0]["source_type"] == "IR_PAGE"
    assert "Investor Day December 8, 2026" in sources[0]["source_excerpt"] and raw in sources[0]["source_excerpt"]
    conn.close()


def test_adjacent_date_cannot_supply_grounding_for_stored_date(tmp_path):
    conn = init_db(tmp_path / "e.db")
    cand = repo.CandidateEvent("AVTR", "Avantor", "investor_day", DAY,
                               confidence=.85, sources=[repo.CandidateSource("IR_PAGE", PAGE)])
    eid, _, _ = repo.upsert_event(conn, cand, today_iso="2026-11-01")
    cand.start_date = "2026-12-09"
    cand.date_grounded = True
    repo.upsert_event(conn, cand, today_iso="2026-11-01")
    # 2026-12-08 review: the stored row was unconfirmed and its date ungrounded, so
    # the grounded, authoritative date REPLACES it. What must never happen is the
    # row confirming on the 8th using evidence for the 9th.
    after = row(conn, eid)
    assert (after["start_date"], after["status"]) == ("2026-12-09", "confirmed")
    assert conn.execute("SELECT COUNT(*) FROM events WHERE start_date=?", (DAY,)).fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("ticker,name,short", [
    ("VEEV", "Veeva Systems Inc.", "Veeva"), ("LLY", "Eli Lilly And Co", "Eli Lilly"),
    ("JNJ", "Johnson & Johnson", "Johnson & Johnson"), ("BDX", "Becton Dickinson", "BD"),
    ("X", "Example Laboratories Holdings Group plc", "Example"), ("X", "Inc.,", ""),
])
def test_short_names(ticker, name, short):
    assert tt.short_company_name(ticker, name) == short


def test_old_title_adopted_tags_merged_and_manual_tasks_untouched(tmp_path, world):
    conn = init_db(tmp_path / "e.db")
    day = (date.today() + timedelta(days=8)).isoformat()
    cand = repo.CandidateEvent("VEEV", "Veeva Systems Inc.", "investor_day", day,
        confidence=.9, date_grounded=True, sources=[repo.CandidateSource("8K", "https://sec.gov/doc")])
    eid, _, _ = repo.upsert_event(conn, cand)
    for title in ("[Investor Day] VEEV", "Analyst day listing (all events)", "VEEV personal note"):
        tt.create_task("L1", title, "personal content", day, tags=["medtech", "keep-me"])
    result = tt.upsert_event_task(conn, row(conn, eid), "L1", tags=["MedTech", "REIT"])
    assert result.action == "adopted" and len(world.tt.tasks) == 3
    assert world.tt.tasks["t1"]["title"] == "VEEV (Veeva) - Investor Day"
    assert world.tt.tasks["t1"]["tags"] == ["medtech", "keep-me", "REIT"]
    assert world.tt.tasks["t2"]["content"] == world.tt.tasks["t3"]["content"] == "personal content"
    assert tt.upsert_event_task(conn, row(conn, eid), "L1").action == "unchanged"
    assert len(world.tt.tasks) == 3
    conn.close()


def test_most_authoritative_document_is_first_and_all_urls_preserved(tmp_path, world):
    conn = init_db(tmp_path / "e.db")
    day = (date.today() + timedelta(days=9)).isoformat()
    cand = repo.CandidateEvent("AVTR", "Avantor, Inc.", "investor_day", day,
        end_date=(date.today() + timedelta(days=10)).isoformat(), multi_day=True,
        confidence=.9, date_grounded=True, sources=[repo.CandidateSource("TAVILY_HIT", "https://news.com/x"),
            repo.CandidateSource("IR_PAGE", PAGE), repo.CandidateSource("8K", "https://sec.gov/doc", "Why")])
    eid, _, _ = repo.upsert_event(conn, cand)
    tt.upsert_event_task(conn, row(conn, eid), "L1")
    content = world.tt.tasks["t1"]["content"]
    assert content.index("- Confirmed by: [SEC filing (8-K)]") < content.index("- Also: https://news.com/x")
    assert f"- Also: {PAGE}" in content and f"- Date: {day} to " in content and "- Why: Why" in content
    conn.close()


def test_urgent_holds_are_in_monday_outputs_and_partial_heartbeat(tmp_path, monkeypatch):
    conn = init_db(tmp_path / "e.db")
    day = (date.today() + timedelta(days=5)).isoformat()
    repo.upsert_event(conn, repo.CandidateEvent("AVTR", "Avantor", "investor_day", None,
        date_imprecise=True, imprecise_hint=repo.CLAIM_PREFIX + day,
        sources=[repo.CandidateSource("TAVILY_HIT", PAGE)]))
    alerts = cli._held_lines(conn)
    assert len(alerts) == 1 and "unconfirmed, check by hand" in alerts[0][0]
    conn.close()
    slack, emails, health = [], [], []
    monkeypatch.setattr(cli.slack_out, "post_monday_digest", lambda c: 0)
    monkeypatch.setattr(cli.slack_out, "_post", slack.append)
    monkeypatch.setattr(cli.gmail_out, "send_html", lambda s, b: emails.append(b))
    monkeypatch.setattr(cli.health_mod, "post_health", health.append)
    args = argparse.Namespace(db=str(tmp_path / "e.db"), dry_run=False, no_slack=False, no_email=False,
        health_discover={"tickers_scanned": 1, "held_urgent": [alerts[0][0]], "unverified_claims": ["AVTR"]})
    assert cli.cmd_monday_digest(args) == 0
    assert "unconfirmed, check by hand" in slack[0]["text"] and PAGE in slack[0]["text"]
    assert PAGE in emails[0] and "unconfirmed, check by hand" in emails[0]
    cli._post_weekly_health(args, datetime.now(timezone.utc))
    assert health[0].status == "partial" and "AVTR" in " ".join(health[0].warnings)


def test_tags_come_from_universe_and_include_reit(tmp_path, monkeypatch):
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "universe.csv").write_text("Ticker,Sector (JP),Subsector (JP)\nAVTR,MedTech,Life Sciences\nWELL,Real Estate,Healthcare Real Estate\n", encoding="utf-8")
    monkeypatch.setenv("COVERAGE_MANAGER_PATH", str(tmp_path))
    assert tt.load_company_tags() == {"AVTR": ["MedTech"], "WELL": ["Real Estate", "REIT"]}


@pytest.mark.parametrize("in_scan_set", [True, False])
def test_weekly_held_rows_retry_issuer_and_long_edgar_even_without_search_hit(tmp_path, monkeypatch, in_scan_set):
    path = tmp_path / "e.db"
    conn = init_db(path)
    day = (date.today() + timedelta(days=10)).isoformat()
    cand = repo.CandidateEvent("AVTR", "Avantor, Inc.", "investor_day", day,
        confidence=.85, date_grounded=True, sources=[repo.CandidateSource("TAVILY_HIT", PDF)])
    eid, _, _ = repo.upsert_event(conn, cand)
    conn.close()
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(cli, "load_scan_universe", lambda: [AVTR] if in_scan_set else [])
    monkeypatch.setattr(cs, "load_held_companies", lambda symbols: [AVTR])
    monkeypatch.setattr(cli, "get_client", lambda: object())
    searched, scans, pages = [], [], []
    monkeypatch.setattr(cli.WebSource, "hits_for", lambda self, ticker, *a, **k: searched.append(ticker) or [])
    def scan(ciks, lookback_days):
        scans.append((ciks, lookback_days))
        return FtsScanResult()
    monkeypatch.setattr(cli.scan_edgar_fts, "scan_universe", scan)
    raw = f"Avantor Investor Day {day}"
    monkeypatch.setattr(cs, "read_company_sources", lambda t, urls, d: pages.append((urls, d)) or ([{
        "ticker": "AVTR", "url": PAGE, "title": "Avantor", "snippet": raw,
        "source_text": raw, "verified": True}], []))
    monkeypatch.setattr(cli, "classify_ticker", lambda *a: ExtractionResult(events=[extracted(PAGE, day)]))
    args = argparse.Namespace(db=str(path), dry_run=False, tickers=None, limit=0, lookback=14,
        tavily_results=5, no_gcal=True, no_ticktick=True, no_slack=True)
    assert cli.cmd_discover(args) == 0
    assert len(scans) == 2 and scans[1][1] >= 180
    assert scans[1][0] == {"0001722482": ["AVTR"]}
    assert pages == [([PDF], day)]
    assert searched == (["AVTR"] if in_scan_set else [])
    conn = init_db(path)
    assert row(conn, eid)["status"] == "confirmed"
    conn.close()


def test_issuer_ownership_does_not_lower_confidence_or_grounding_bars(tmp_path):
    conn = init_db(tmp_path / "e.db")
    for ticker, confidence, grounded in (("LOW", .84, True), ("NODATE", .95, False)):
        c = repo.CandidateEvent(ticker, ticker, "investor_day", DAY,
            confidence=confidence, date_grounded=grounded,
            sources=[repo.CandidateSource("IR_PAGE", PAGE)])
        assert repo.upsert_event(conn, c, today_iso="2026-11-01")[1] != "confirmed"
    conn.close()


def test_later_year_claim_is_not_swallowed_by_retired_placeholder(tmp_path):
    conn = init_db(tmp_path / "e.db")
    hint = repo.CandidateEvent("AVTR", "Avantor", "investor_day", None, date_imprecise=True,
                               imprecise_hint=repo.CLAIM_PREFIX + DAY)
    first, _, _ = repo.upsert_event(conn, hint)
    repo.retire_event(conn, first, "superseded")
    hint.imprecise_hint = repo.CLAIM_PREFIX + "2027-12-08"
    second, status, _ = repo.upsert_event(conn, hint)
    assert second != first and status == "tentative"
    repo.upsert_event(conn, repo.CandidateEvent("AVTR", "Avantor", "investor_day", DAY))
    assert row(conn, second)["status"] == "tentative"
    conn.close()


def test_missing_sector_metadata_does_not_block_push(tmp_path, monkeypatch, world):
    conn = init_db(tmp_path / "e.db")
    day = (date.today() + timedelta(days=10)).isoformat()
    repo.upsert_event(conn, repo.CandidateEvent("AVTR", "Avantor", "investor_day", day,
        confidence=.9, date_grounded=True, sources=[repo.CandidateSource("IR_PAGE", PAGE)]))
    def missing():
        raise OSError("universe unreadable")
    monkeypatch.setattr(tt, "load_company_tags", missing)
    result = cli._fan_out_confirmed(conn, argparse.Namespace(no_gcal=False, no_ticktick=False, no_slack=False))
    assert len(world.tt.tasks) == 1 and result["fanout_errors"] == 0
    assert result["ticktick_untagged"] == ["AVTR: universe unreadable"]
    conn.close()


def test_identity_text_cannot_ground_an_unseen_date(tmp_path):
    raw = "Investor Day date to be announced."
    identity = "Avantor annual report. December 8, 2026."
    event = extracted()
    hit = {"url": PDF, "source_text": raw, "identity_text": identity}
    grounded = cli._event_grounded(event, {PDF: cli._raw_web_text(hit)})
    cand = cli._to_candidate(AVTR, event, set(), grounded, {PDF: raw}, (), {PDF: identity})
    assert cand.sources[0].source_type == "IR_PAGE" and not cand.date_grounded
    conn = init_db(tmp_path / "e.db")
    assert repo.upsert_event(conn, cand, today_iso="2026-11-01")[1] == "tentative"
    conn.close()


def test_q4_timestamp_keeps_publishers_local_date():
    utc = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
    stamp = int(utc.timestamp() * 1000)
    assert cs._feed_date(f"/Date({stamp}+0900)/") == "2026-12-08"
    assert cs._feed_date("2026-12-08T08:00:00+09:00") == "2026-12-08"
