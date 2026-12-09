"""scripts/event_materials.py: which events still owe work, and what the task says."""
from datetime import date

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
    waiting = em.pending([_task(DONE)], date(2026, 12, 10), tmp_path)
    assert waiting[0]["reason"] == "transcript not posted yet (2 days after the event)"
    assert not waiting[0]["overdue"] and em.work_waiting(waiting)

    m = _manifest(tmp_path)
    em.record(m, "transcript", "not_posted", date(2026, 12, 10))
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
    assert block.startswith("Takeaways (materials read 2026-12-08)\n- a\n- b\n- c\n- d\n- e\n\nMaterials from the day\n")
    lines = block.splitlines()
    assert "- Deck: filed - Avantor-2026-Investor-Day.pdf" in lines
    assert "- Press release: none provided (not checked)" in lines
    assert "- Transcript: not posted yet (not checked, 2 days after the event)" in lines
    assert "- Webcast / replay: [Webcast](https://x.test/w)" in lines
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
    m = _manifest(tmp_path)
    em.record(m, "transcript", "filed", D8, file="t.txt")
    em.record(m, "deck", "not_posted", D8)
    em.save_manifest(m, tmp_path)
    late = em.pending([_task(DONE)], date(2026, 12, 20), tmp_path)
    assert late[0]["reason"] == "deck not posted yet (12 days after the event)" and not late[0]["overdue"]
    em.record(m, "deck", "filed", date(2026, 12, 20), file="d.pdf")
    em.save_manifest(m, tmp_path)
    assert em.pending([_task(DONE)], date(2026, 12, 20), tmp_path) == []
