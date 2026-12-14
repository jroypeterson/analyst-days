"""scripts/event_materials.py: which events still owe work, and what the task says."""
from datetime import date, timedelta

import pytest

from scripts import event_materials as em
from src.outputs import ticktick as tt

KEY = "analyst-days key: AVTR|investor_day|2026-12-08|2026-12-08"
BODY = f"- Company: Avantor, Inc.\n- Event: Investor Day\n\n{KEY}\nJP note\n"
DONE = "Takeaways (materials read 2026-12-08)\n- a\n\n" + BODY
D8 = date(2026, 12, 8)


def _task(content=BODY, tid="t1"):
    return {"id": tid, "title": "AVTR (Avantor) - Investor Day", "content": content}


def _manifest(tmp_path, **over):
    ev = em.parse_task(_task())
    m = em.load_manifest(ev, tmp_path)
    m.update(over)
    return m


def _site_done(tmp_path):
    """The company-website check (JP 2026-12-11) already recorded, for tests about transcripts."""
    m = _manifest(tmp_path)
    em.record_site_check(m, D8, "https://ir.avantor.test/events", "nothing beyond the files above")
    em.save_manifest(m, tmp_path)


def test_pending_lists_only_held_events_without_takeaways(tmp_path):
    future = _task(BODY.replace("2026-12-08", "2026-12-20"), "t2")
    old = _task(BODY.replace("2026-12-08", "2026-11-01"), "t3")
    note = {"id": "t5", "title": "Analyst day listing (all events)", "content": "link"}
    got = em.pending([_task(), future, old, note], D8, tmp_path)
    assert [(e["task"]["id"], e["reason"]) for e in got] == [("t1", "no takeaways yet")]
    assert got[0]["company"] == "Avantor, Inc."
    assert em.pending([_task()], date(2026, 12, 7), tmp_path) == []      # not held yet


def test_a_multi_day_event_waits_for_its_last_day(tmp_path):
    task = _task(BODY.replace("2026-12-08|2026-12-08", "2026-12-08|2026-12-09"))
    assert em.pending([task], D8, tmp_path) == []
    assert len(em.pending([task], date(2026, 12, 9), tmp_path)) == 1


def test_takeaways_alone_do_not_close_an_event_a_transcript_does(tmp_path):
    """JP 2026-12-08: every day should have a transcript; none after a week means
    we make our own. So the event stays open until one is filed or ruled out."""
    _site_done(tmp_path)
    waiting = em.pending([_task(DONE)], date(2026, 12, 10), tmp_path)
    assert waiting[0]["reason"] == "own transcript not made yet; transcript not posted yet (2 days after the event)"
    assert not waiting[0]["overdue"] and em.work_waiting(waiting)

    m = _manifest(tmp_path)
    em.record(m, "transcript", "not_posted", date(2026, 12, 10))
    em.record(m, "own_transcript", "not_posted", date(2026, 12, 10), detail="recording not out yet")
    em.save_manifest(m, tmp_path)
    looked = em.pending([_task(DONE)], date(2026, 12, 10), tmp_path)
    assert looked[0]["checked_today"] and not em.work_waiting(looked)      # looked today: quiet
    assert em.work_waiting(em.pending([_task(DONE)], date(2026, 12, 11), tmp_path))   # asks again tomorrow

    late = em.pending([_task(DONE)], date(2026, 12, 15), tmp_path)
    assert late[0]["overdue"] and "make our own from the audio" in late[0]["reason"]
    em.record(m, "transcript", "not_posted", date(2026, 12, 15))
    em.save_manifest(m, tmp_path)
    still = em.pending([_task(DONE)], date(2026, 12, 15), tmp_path)
    assert em.work_waiting(still)                 # overdue stays due even when looked for today

    em.record(m, "transcript", "filed", date(2026, 12, 16), file="t.txt", source="Fiscal.ai (Quartr)")
    em.save_manifest(m, tmp_path)
    # JP 2026-12-09: our own is made for every event, so Fiscal.ai's alone does not close it
    owed = em.pending([_task(DONE)], date(2026, 12, 16), tmp_path)
    assert owed[0]["reason"] == "own transcript not made yet (8 days after the event)" and not owed[0]["overdue"]
    em.record(m, "own_transcript", "filed", date(2026, 12, 16), file="own.txt")
    em.save_manifest(m, tmp_path)
    assert em.pending([_task(DONE)], date(2026, 12, 16), tmp_path) == []
    assert em.pending([_task(DONE)], date(2027, 3, 1), tmp_path) == []


def test_a_filed_item_replaces_not_posted_and_is_never_downgraded(tmp_path):
    m = _manifest(tmp_path)
    em.record(m, "transcript", "not_posted", D8)
    em.record(m, "transcript", "filed", D8, file="t.txt")
    em.record(m, "transcript", "not_posted", date(2026, 12, 9))
    assert [(o["kind"], o["status"]) for o in m["materials"]] == [("transcript", "filed")]
    em.record(m, "deck", "filed", D8, file="1.pdf", url="u1")
    em.record(m, "deck", "filed", D8, file="2.pdf", url="u2")
    em.record(m, "deck", "filed", D8, file="1.pdf", url="u1")
    assert sorted(o["file"] for o in m["materials"] if o["kind"] == "deck") == ["1.pdf", "2.pdf"]


def test_the_task_names_every_expected_material_even_the_missing_ones(tmp_path):
    m = _manifest(tmp_path, takeaways=list("abcde"), takeaways_read="2026-12-08")
    em.record(m, "deck", "filed", D8, file="Avantor-2026-Investor-Day.pdf", source="company")
    em.record(m, "webcast", "link", D8, title="Webcast", url="https://x.test/w")
    block = em.render_block(m, date(2026, 12, 10))
    assert block.startswith("Takeaways (materials read 2026-12-08)\n- a\n- b\n- c\n- d\n- e\n\nStock reaction (close to close)\n- not looked up yet\n\nMaterials from the day\n")
    lines = block.splitlines()
    assert "- Deck: filed - Avantor-2026-Investor-Day.pdf" in lines
    assert "- Press release: none provided (not checked)" in lines
    assert "- Transcript: not posted yet (not checked, 2 days after the event)" in lines
    assert "- Webcast / replay: [Webcast](https://x.test/w)" in lines
    assert "- Own transcript: not made yet (not checked)" in lines
    late = em.render_block(m, date(2026, 12, 15))
    assert "NONE posted 7 days after the event" in late and "to be made from the webcast audio" in late
    em.record(m, "transcript", "filed", date(2026, 12, 15), file="t.txt", source="Fiscal.ai (Quartr)")
    assert "- Transcript: filed - t.txt (Fiscal.ai (Quartr))" in em.render_block(m, date(2026, 12, 15))


def test_the_block_goes_first_replaces_an_earlier_one_and_keeps_the_rest(tmp_path):
    m = _manifest(tmp_path, takeaways=list("abcde"), takeaways_read="2026-12-08")
    out = em.with_takeaways(BODY, em.render_block(m, D8))
    assert out.endswith(BODY) and em.parse_task(_task(out))["has_takeaways"]
    again = em.with_takeaways(out, em.render_block(m, date(2026, 12, 9)))
    assert again.count(tt.TAKEAWAYS_HEADER) == 1 and again.endswith(BODY)


def test_exactly_five_takeaways_or_nothing_is_written(tmp_path):
    assert em.clean_takeaways(["- one", "two", "", "* three", "four", "five"]) == \
        ["one", "two", "three", "four", "five"]
    with pytest.raises(SystemExit):
        em.clean_takeaways(["one", "two", "three", "four"])
    with pytest.raises(SystemExit):
        em.render_block(_manifest(tmp_path, takeaways=["only one"]), D8)
    with pytest.raises(SystemExit):
        em.with_takeaways("legacy body with no generated block\n" + KEY, "x")


def test_a_name_that_says_nothing_gets_ticker_year_and_event():
    url = "https://s203.q4cdn.com/636242992/files/doc_events/2026/Dec/08/Press-Release.pdf"
    assert em.filed_name(url, "jnj", "2026-12-08", "2026 Enterprise Business Review") == \
        "JNJ 2026 2026 Enterprise Business Review press release.pdf"
    kept = "https://s202.q4cdn.com/498171784/files/content_files/Avantor-2026-Investor-Day.pdf"
    assert em.filed_name(kept, "AVTR", "2026-12-08", "Avantor Investor Day") == "Avantor-2026-Investor-Day.pdf"
    assert em.guess_kind("Press Release", "x.pdf") == "press_release"
    assert em.guess_kind("Presentation", "Avantor-2026-Investor-Day.pdf") == "deck"
    assert em.guess_kind("", "IQV transcript.txt") == "transcript"


def test_a_deck_recorded_as_not_posted_keeps_the_event_open_without_escalating(tmp_path):
    _site_done(tmp_path)
    m = _manifest(tmp_path)
    em.record(m, "transcript", "filed", D8, file="t.txt")
    em.record(m, "own_transcript", "none", D8, detail="no recording")
    em.record(m, "deck", "not_posted", D8)
    em.save_manifest(m, tmp_path)
    late = em.pending([_task(DONE)], date(2026, 12, 20), tmp_path)
    assert late[0]["reason"] == "deck not posted yet (12 days after the event)" and not late[0]["overdue"]
    em.record(m, "deck", "filed", date(2026, 12, 20), file="d.pdf")
    em.save_manifest(m, tmp_path)
    assert em.pending([_task(DONE)], date(2026, 12, 20), tmp_path) == []


# --- stock reaction and storage folder (JP 2026-12-09) ---------------------------------
CLOSES = {"AVTR": [("2026-12-04", 10.0), ("2026-12-07", 10.0), ("2026-12-08", 9.0), ("2026-12-09", 9.9)],
          "^GSPC": [("2026-12-07", 100.0), ("2026-12-08", 101.0), ("2026-12-09", 101.0)],
          "XLV": [("2026-12-07", 50.0), ("2026-12-08", 49.0), ("2026-12-09", 49.49)]}


def _fake_closes(symbol, lo, hi):
    return CLOSES[symbol]


def test_reaction_is_prior_close_to_event_close_with_benchmarks_and_the_next_day():
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", True, date(2026, 12, 10), _fake_closes)
    assert r["stock"]["pct"] == -10.0 and r["stock"]["prev_day"] == "2026-12-07"
    assert r["stock"]["next_pct"] == 10.0 and r["stock"]["next_day"] == "2026-12-09"
    assert [(b["label"], b["move"]["pct"]) for b in r["benchmarks"]] == [("S&P 500", 1.0), ("healthcare (XLV)", -2.0)]
    m = {"ticker": "AVTR", "start": "2026-12-08", "end": "2026-12-08", "reaction": r}
    assert em.reaction_lines(m) == [
        "- 2026-12-08: AVTR -10.0% (close 9.00 from 10.00 on 2026-12-07); S&P 500 +1.0%; healthcare (XLV) -2.0%",
        "- Next trading day 2026-12-09: AVTR +10.0%; S&P 500 +0.0%; healthcare (XLV) +1.0%"]


def test_no_close_on_the_event_day_is_said_never_guessed_from_another_day():
    early = lambda s, lo, hi: [c for c in CLOSES[s] if c[0] < "2026-12-08"]
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", False, date(2026, 12, 8), early)
    assert r["stock"] is None and [b["label"] for b in r["benchmarks"]] == ["S&P 500"]
    m = {"ticker": "AVTR", "start": "2026-12-08", "end": "2026-12-08", "reaction": r}
    assert em.reaction_lines(m) == ["- no closing price for AVTR on 2026-12-08 yet (checked 2026-12-08)"]


def test_a_two_day_event_is_measured_from_before_day_one_to_the_close_of_day_two():
    r = em.stock_reaction("AVTR", "2026-12-07", "2026-12-08", False, date(2026, 12, 10), _fake_closes)
    assert r["stock"]["prev_day"] == "2026-12-04" and r["stock"]["pct"] == -10.0


def test_foreign_tickers_get_the_price_symbol_and_their_own_index():
    assert em.yahoo_symbol("GN DC") == "GN.CO" and em.yahoo_symbol("COH.AX") == "COH.AX"
    assert em.benchmarks("COH.AX", True) == [("^AXJO", "ASX 200")]
    assert em.benchmarks("JPM", False) == [("^GSPC", "S&P 500")]


def test_ensure_reaction_waits_for_the_event_and_stops_once_the_next_day_is_in(tmp_path):
    m = _manifest(tmp_path)
    assert not em.ensure_reaction(m, date(2026, 12, 7), _fake_closes)      # not held yet
    assert em.ensure_reaction(m, date(2026, 12, 10), _fake_closes)
    assert not em.ensure_reaction(m, date(2026, 12, 11), _fake_closes)     # complete: no more lookups


def test_the_storage_folder_is_printed_first_under_materials(tmp_path):
    m = _manifest(tmp_path, takeaways=list("abcde"), takeaways_read="2026-12-08")
    m["folder"] = "Dropbox\\Companies\\AVTR_Avantor\\Company Docs"
    lines = em.render_block(m, D8).splitlines()
    assert lines[lines.index("Materials from the day") + 1] == "- Stored in: Dropbox\\Companies\\AVTR_Avantor\\Company Docs"


def test_a_task_in_the_old_bracket_format_is_still_an_event_and_keeps_its_body():
    old = {"id": "x", "title": "[Investor Day] AFRM", "dueDate": "2026-05-12T09:00:00.000+0000",
           "content": "Affirm Holdings Inc\nConfidence: 0.92\nSource: https://x.test/a\n\nWhy."}
    ev = em.parse_task(old)
    assert (ev["ticker"], ev["event_type"], ev["start"], ev["company"]) == ("AFRM", "investor_day", "2026-05-12", "Affirm Holdings Inc")
    assert not ev["has_takeaways"]
    out = em.with_takeaways(old["content"], "Takeaways (materials read 2026-12-09)\n- a\n\n")
    assert out.endswith(old["content"]) and em.with_takeaways(out, "Takeaways B\n\n") == "Takeaways B\n\n" + old["content"]
    assert em.parse_task(dict(old, content=out))["has_takeaways"]
    assert em.parse_task({"id": "n", "title": "CAH IR day", "dueDate": "2025-06-12T09:00:00.000+0000", "content": ""}) is None


def test_a_bar_dated_today_is_a_live_price_and_is_never_reported_as_a_close():
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", False, date(2026, 12, 9), _fake_closes)
    assert r["stock"]["pct"] == -10.0 and "next_pct" not in r["stock"]        # 12-09 bar ignored
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", False, date(2026, 12, 8), _fake_closes)
    assert r["stock"] is None


def test_a_ticker_with_a_space_in_it_is_still_read_from_the_key_line():
    body = "- Company: GN Store Nord A/S\n- Event: Capital Markets Day\n\nanalyst-days key: GN DC|capital_markets_day|2027-02-24|2027-02-24"
    ev = em.parse_task({"id": "g", "title": "GN DC (GN Store Nord A/S) - Capital Markets Day", "content": body})
    assert (ev["ticker"], ev["event_type"], ev["start"]) == ("GN DC", "capital_markets_day", "2027-02-24")


def test_an_event_whose_last_day_has_no_close_gets_no_move_rather_than_an_earlier_days():
    # A two-day event ending 2026-12-12, a Saturday: bars exist on the 8th and 9th, none on the last day.
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-12", False, date(2026, 12, 20), _fake_closes)
    assert r["stock"] is None


# --- own transcript first, scored against Fiscal.ai's (JP 2026-12-09) -------------------
def _talk(n, names=("Ann Lee", "Bo Ray")):
    out = []
    for i in range(n):
        out += [f"[00:{i:02d}:00] {names[i % 2]}",
                " ".join("abcdefghijklmnop"[i] + "abcdefghijklmnopqrst"[k] + "word" for k in range(20)) + f" grew {i + 3}% to ${i + 1}.5 billion.", ""]
    return "\n".join(out)


def test_an_own_transcript_made_on_day_zero_keeps_the_event_open_only_for_fiscals(tmp_path):
    _site_done(tmp_path)
    m = _manifest(tmp_path)
    em.record(m, "own_transcript", "filed", D8, file="own.txt", source="own transcript (Whisper, Mac Studio)")
    em.save_manifest(m, tmp_path)
    got = em.pending([_task(DONE)], date(2026, 12, 17), tmp_path)
    assert got[0]["reason"] == "transcript not posted yet (9 days after the event)" and not got[0]["overdue"]
    block = em.render_block(dict(m, takeaways=list("abcde"), takeaways_read="2026-12-08"), date(2026, 12, 17))
    assert "NONE posted" not in block and "- Own transcript: filed - own.txt" in block


def test_both_transcripts_filed_are_scored_once_logged_and_shown_on_the_task(tmp_path):
    (tmp_path / "ref.txt").write_text(_talk(12), encoding="utf-8")
    own = _talk(12).replace("deword", "wrong").replace("grew 7%", "grew 70%")
    (tmp_path / "own.txt").write_text("T D - x\nMade by: Whisper (m) on Mac\nSpeakers: test\n\n" + own, encoding="utf-8")
    m = _manifest(tmp_path)
    em.record(m, "own_transcript", "filed", D8, file="own.txt", source="own transcript (Whisper, Mac Studio)")
    log = tmp_path / "q.jsonl"
    assert em.score_transcripts(m, tmp_path, D8, log) is None and not log.exists()     # nothing to score against
    em.record(m, "transcript", "filed", D8, file="ref.txt", source="Fiscal.ai (Quartr)")
    row = em.score_transcripts(m, tmp_path, D8, log)
    assert row["substituted"] == 2 and row["missed"] == row["extra"] == 0
    assert row["ref_numbers"] == 24 and row["numbers_found"] == round(23 / 24, 4)
    assert row["speaker_accuracy"] == 1.0 and row["made_by"] == "Whisper (m) on Mac"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    own_item = [o for o in m["materials"] if o["kind"] == "own_transcript"][0]
    assert own_item["detail"].startswith("against Fiscal.ai's: word accuracy 99.")
    assert em.score_transcripts(m, tmp_path, date(2026, 12, 9), log) is None             # unchanged: not logged twice
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    em.record(m, "transcript", "filed", D8, file="ref.txt", source="company")            # only Fiscal.ai's is the reference
    m["materials"] = [o for o in m["materials"] if o["source"] != "Fiscal.ai (Quartr)"]
    m.pop("transcript_quality")
    assert em.score_transcripts(m, tmp_path, D8, log) is None


def test_only_a_file_we_made_is_ever_replaced(tmp_path):
    docs, work = tmp_path / "docs", tmp_path / "work"
    docs.mkdir(); work.mkdir()
    (docs / "a.txt").write_text("old", encoding="utf-8")
    (work / "a.txt").write_text("newer text", encoding="utf-8")
    import pytest
    with pytest.raises(SystemExit):
        em.file_into(docs, work / "a.txt")
    em.file_into(docs, work / "a.txt", replace=True)
    assert (docs / "a.txt").read_text(encoding="utf-8") == "newer text"


def test_a_task_jp_typed_is_an_event_only_when_registered_and_his_words_are_kept(tmp_path):
    import json
    reg = tmp_path / "hand.json"
    reg.write_text(json.dumps({"tasks": [{"title": "CAH IR day", "due": "2025-06-12", "ticker": "CAH",
                   "company": "Cardinal Health", "event_type": "investor_day", "start": "2025-06-12"},
                   {"title": "SOLV", "due": "2025-03-02", "ticker": "SOLV", "company": "Solventum",
                    "event_type": "investor_day", "start": "2025-03-20"}]}), encoding="utf-8")
    task = {"id": "n", "title": "CAH IR day ", "dueDate": "2025-06-12T09:00:00.000+0000", "content": ""}
    ev = em._parse_hand(task, reg)
    assert (ev["ticker"], ev["start"], ev["hand"], ev["has_takeaways"]) == ("CAH", "2025-06-12", True, False)
    assert em._parse_hand(dict(task, title="CAH dinner"), reg) is None           # not registered: untouched
    assert em._parse_hand(dict(task, dueDate="2025-06-13T09:00:00.000+0000"), reg) is None
    # the event's real date comes from the registry, not from the day JP pencilled in
    solv = em._parse_hand({"id": "s", "title": "SOLV ", "dueDate": "2025-03-02T09:00:00.000+0000"}, reg)
    assert solv["start"] == solv["end"] == "2025-03-20"
    block = "Takeaways (materials read 2026-12-09)\n- a\n\n"
    assert em.with_takeaways("", block, hand=True) == block
    kept = em.with_takeaways("ask about GLP-1", block, hand=True)
    assert kept == block + "JP's own note:\nask about GLP-1"
    assert em.with_takeaways(kept, "Takeaways B\n\n", hand=True) == "Takeaways B\n\nJP's own note:\nask about GLP-1"
    assert em._parse_hand(dict(task, content=kept), reg)["has_takeaways"]


def test_a_bare_foreign_ticker_gets_its_exchange_suffix_for_prices():
    assert em.price_ticker("YPSN", {"Exchange Code": "EBS"}) == "YPSN.SW"
    assert em.price_ticker("COH.AX", {"Exchange Code": "ASX"}) == "COH.AX"      # already carries one
    assert em.price_ticker("GN DC", {"Exchange Code": "CPH"}) == "GN DC"        # yahoo_symbol handles this form
    assert em.price_ticker("JNJ", {"Exchange Code": "NYQ"}) == em.price_ticker("JNJ", {}) == "JNJ"
    assert em.benchmarks(em.yahoo_symbol("YPSN.SW"), True) == [("^SSMI", "SMI")]


def test_fiscals_transcript_alone_does_not_close_an_event_our_own_is_still_owed(tmp_path):
    _site_done(tmp_path)
    m = _manifest(tmp_path)
    em.record(m, "transcript", "filed", D8, file="t.txt", source="Fiscal.ai (Quartr)")
    em.save_manifest(m, tmp_path)
    got = em.pending([_task(DONE)], date(2026, 12, 9), tmp_path)
    assert [e["reason"] for e in got] == ["own transcript not made yet (1 days after the event)"]
    assert em.work_waiting(got)


# --- key comp beside the stock (JP 2026-12-11) -----------------------------------------
PEER_CLOSES = dict(CLOSES, TMO=[("2026-12-07", 200.0), ("2026-12-08", 204.0), ("2026-12-09", 201.96)],
                   DHR=[("2026-12-07", 100.0), ("2026-12-08", 97.0), ("2026-12-09", 97.0)])


def test_the_key_comp_is_printed_after_the_indexes_on_both_days():
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", True, date(2026, 12, 10),
                          lambda s, lo, hi: PEER_CLOSES[s], ["TMO", "DHR"])
    m = {"ticker": "AVTR", "start": "2026-12-08", "end": "2026-12-08", "reaction": r}
    assert em.reaction_lines(m) == [
        "- 2026-12-08: AVTR -10.0% (close 9.00 from 10.00 on 2026-12-07); S&P 500 +1.0%; healthcare (XLV) -2.0%; key comps TMO +2.0%, DHR -3.0%",
        "- Next trading day 2026-12-09: AVTR +10.0%; S&P 500 +0.0%; healthcare (XLV) +1.0%; key comps TMO -1.0%, DHR +0.0%"]


def test_a_comp_with_no_price_is_said_and_does_not_lose_the_stock_move():
    def closes(s, lo, hi):
        if s == "GONE":
            raise RuntimeError("delisted")
        return PEER_CLOSES[s]
    r = em.stock_reaction("AVTR", "2026-12-08", "2026-12-08", False, date(2026, 12, 10), closes, ["GONE"])
    m = {"ticker": "AVTR", "start": "2026-12-08", "end": "2026-12-08", "reaction": r}
    assert em.reaction_lines(m) == [
        "- 2026-12-08: AVTR -10.0% (close 9.00 from 10.00 on 2026-12-07); S&P 500 +1.0%; key comp GONE no price",
        "- Next trading day 2026-12-09: AVTR +10.0%; S&P 500 +0.0%"]


def test_key_comps_come_from_the_hand_kept_file_at_most_two_and_none_when_unlisted(tmp_path):
    f = tmp_path / "comps.json"
    f.write_text('{"CAH": ["MCK", "COR", "ABC"], "DGX": ["LH"]}', encoding="utf-8")
    assert em.key_comps("cah", f) == ["MCK", "COR"] and em.key_comps("DGX", f) == ["LH"]
    assert em.key_comps("ROIV", f) == [] and em.key_comps("DGX", tmp_path / "absent.json") == []


def test_a_comp_added_later_is_looked_up_once_for_an_event_already_complete(tmp_path, monkeypatch):
    m = _manifest(tmp_path)
    closes = lambda s, lo, hi: PEER_CLOSES[s]
    assert em.ensure_reaction(m, date(2026, 12, 10), closes) and m["reaction"]["comps"] == []
    assert not em.ensure_reaction(m, date(2026, 12, 11), closes)
    f = tmp_path / "comps.json"
    f.write_text('{"AVTR": ["TMO"]}', encoding="utf-8")
    monkeypatch.setattr(em, "KEY_COMPS", f)
    assert em.ensure_reaction(m, date(2026, 12, 11), closes)
    assert m["reaction"]["comps"][0]["move"]["pct"] == 2.0
    assert not em.ensure_reaction(m, date(2026, 12, 11), closes)           # and then it stops
    assert not em.ensure_reaction(m, date(2026, 12, 12), closes)


def test_a_comp_on_file_does_not_make_a_day_with_no_close_yet_look_up_twice(tmp_path, monkeypatch):
    f = tmp_path / "comps.json"
    f.write_text('{"AVTR": ["TMO"]}', encoding="utf-8")
    monkeypatch.setattr(em, "KEY_COMPS", f)
    m = _manifest(tmp_path)
    early = lambda s, lo, hi: [c for c in PEER_CLOSES[s] if c[0] < "2026-12-08"]
    assert em.ensure_reaction(m, date(2026, 12, 8), early) and m["reaction"]["stock"] is None
    assert not em.ensure_reaction(m, date(2026, 12, 8), early)


# --- the company's own site is always read (JP 2026-12-11) ------------------------------
def _both_transcripts(tmp_path):
    m = _manifest(tmp_path)
    em.record(m, "transcript", "filed", D8, file="t.txt", source="Fiscal.ai (Quartr)")
    em.record(m, "own_transcript", "filed", D8, file="own.txt")
    em.save_manifest(m, tmp_path)
    return m


def test_an_event_with_everything_filed_stays_open_until_the_company_site_check_is_recorded(tmp_path):
    m = _both_transcripts(tmp_path)
    got = em.pending([_task(DONE)], date(2026, 12, 10), tmp_path)
    assert [e["reason"] for e in got] == [em.SITE_REASON] and em.work_waiting(got)
    em.record_site_check(m, date(2026, 12, 10), "https://ir.avantor.test/events", "nothing beyond the files above")
    em.save_manifest(m, tmp_path)
    assert em.pending([_task(DONE)], date(2026, 12, 10), tmp_path) == []
    block = em.render_block(dict(m, takeaways=list("abcde"), takeaways_read="2026-12-08"), date(2026, 12, 10))
    assert block.rstrip().endswith("- Company website: checked 2026-12-10, nothing beyond the files above "
                                   "([page](https://ir.avantor.test/events))")


def test_the_site_check_is_owed_beside_a_transcript_and_looking_for_the_transcript_does_not_quiet_it(tmp_path):
    m = _manifest(tmp_path)
    em.record(m, "transcript", "not_posted", date(2026, 12, 10))
    em.record(m, "own_transcript", "filed", D8, file="own.txt")
    em.save_manifest(m, tmp_path)
    got = em.pending([_task(DONE)], date(2026, 12, 10), tmp_path)
    assert got[0]["reason"] == f"transcript not posted yet; {em.SITE_REASON} (2 days after the event)"
    assert not got[0]["checked_today"] and em.work_waiting(got)


def test_a_site_check_needs_the_page_and_what_was_found_and_old_events_are_not_asked(tmp_path):
    m = _both_transcripts(tmp_path)
    for url, found in (("", "nothing"), ("ir.avantor.test", "nothing"), ("https://ir.avantor.test", "  ")):
        with pytest.raises(SystemExit):
            em.record_site_check(m, D8, url, found)
    assert "site_check" not in m
    assert em.pending([_task(DONE)], D8 + timedelta(days=em.WINDOW_DAYS), tmp_path) != []
    assert em.pending([_task(DONE)], D8 + timedelta(days=em.WINDOW_DAYS + 1), tmp_path) == []


# --- the company's own transcript as a second reference (JP 2026-12-14) -----------------
def test_ours_and_fiscals_are_each_scored_against_the_companys_transcript(tmp_path, monkeypatch):
    import transcript_quality as tq
    spoken = [" ".join(f"p{i}w{k}" for k in range(60)) + f" grew {i + 3}% to ${i + 1}.5 billion." for i in range(24)]
    monkeypatch.setattr(tq, "read_pdf_pages", lambda path: [[f"{i + 1}", "Ann Lee", s] for i, s in enumerate(spoken)])
    stamp = lambda rows: "\n".join(f"[00:{i:02d}:00] Ann Lee\n{s}\n" for i, s in rows)
    (tmp_path / "co.pdf").write_bytes(b"%PDF")
    (tmp_path / "fis.txt").write_text(stamp([(i, s) for i, s in enumerate(spoken) if not 6 <= i < 16]), encoding="utf-8")
    (tmp_path / "own.txt").write_text("T D - x\nMade by: Whisper (m) on Mac\nSpeakers: test\n\n"
                                      + stamp(list(enumerate(spoken))).replace("p3w5 ", "wrong "), encoding="utf-8")
    m = _manifest(tmp_path)
    log = tmp_path / "q.jsonl"
    assert em.score_company(m, tmp_path, D8, log) is None                              # no company transcript filed
    em.record(m, "other", "filed", D8, file="co.pdf", title="Avantor's own transcript of the day (company-issued)")
    em.record(m, "other", "filed", D8, file="bios.pdf", title="Presenter biographies")
    assert em.company_transcript(m)["file"] == "co.pdf"
    assert em.score_company(m, tmp_path, D8, log) is None and not log.exists()         # nothing of ours or Fiscal's yet
    em.record(m, "own_transcript", "filed", D8, file="own.txt", source="own transcript (Whisper, Mac Studio)")
    em.record(m, "transcript", "filed", D8, file="fis.txt", source="Fiscal.ai (Quartr)")
    em.score_transcripts(m, tmp_path, D8, tmp_path / "main.jsonl")
    got = em.score_company(m, tmp_path, D8, log)
    assert got["own"]["substituted"] == 1 and got["own"]["longest_missing_stretch"] == 0
    assert got["own"]["reference"] == "company transcript" and got["own"]["made_by"] == "Whisper (m) on Mac"
    assert got["fiscal"]["made_by"] == "Fiscal.ai (Quartr) transcript" and 640 <= got["fiscal"]["longest_missing_stretch"] <= 680
    item = lambda kind: [o for o in m["materials"] if o["kind"] == kind][0]["detail"]
    assert item("own_transcript").startswith("against Fiscal.ai's: word accuracy ")
    assert "; against the company's own transcript: word accuracy 99.9%, numbers found 99.9%" in item("own_transcript")
    assert item("transcript").startswith("against the company's own transcript: word accuracy ")
    assert item("transcript").endswith("words in a row of the company's transcript are not in this recording")
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2
    before = item("own_transcript")
    em.score_transcripts(m, tmp_path, date(2026, 12, 9), tmp_path / "main.jsonl")
    em.score_company(m, tmp_path, date(2026, 12, 9), log)
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2 and item("own_transcript") == before   # unchanged: once
    em.score_company(m, tmp_path, date(2026, 12, 10), log)          # run on its own, as `company-scores` does
    assert item("own_transcript") == before and item("own_transcript").count("against the company's") == 1
