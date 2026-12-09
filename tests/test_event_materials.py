"""scripts/event_materials.py: which events are waiting, and where takeaways go."""
from datetime import date

import pytest

from scripts import event_materials as em
from src.outputs import ticktick as tt

KEY = "analyst-days key: AVTR|investor_day|2026-12-08|2026-12-08"
BODY = f"- Company: Avantor, Inc.\n- Event: Investor Day\n\n{KEY}\nJP note\n"


def _task(content=BODY, tid="t1"):
    return {"id": tid, "title": "AVTR (Avantor) - Investor Day", "content": content}


def test_pending_lists_only_held_events_without_takeaways():
    future = _task(BODY.replace("2026-12-08", "2026-12-20"), "t2")
    old = _task(BODY.replace("2026-12-08", "2026-11-01"), "t3")
    done = _task("Takeaways (materials read 2026-12-08)\n- a\n\n" + BODY, "t4")
    note = {"id": "t5", "title": "Analyst day listing (all events)", "content": "link"}
    got = em.pending([_task(), future, old, done, note], date(2026, 12, 8))
    assert [e["task"]["id"] for e in got] == ["t1"]
    assert got[0]["company"] == "Avantor, Inc."
    assert em.pending([_task()], date(2026, 12, 7)) == []      # not held yet


def test_a_multi_day_event_waits_for_its_last_day():
    task = _task(BODY.replace("2026-12-08|2026-12-08", "2026-12-08|2026-12-09"))
    assert em.pending([task], date(2026, 12, 8)) == []
    assert len(em.pending([task], date(2026, 12, 9))) == 1


def test_takeaways_go_first_replace_an_earlier_set_and_keep_the_rest():
    block = em.takeaways_block(["- one", "two", "", "* three", "four", "five"], date(2026, 12, 8), "deck.pdf")
    out = em.with_takeaways(BODY, block)
    assert out.startswith("Takeaways (materials read 2026-12-08)\n- one\n- two\n- three\n- four\n- five\n- Materials: deck.pdf\n\n- Company:")
    assert out.endswith(BODY)
    again = em.with_takeaways(out, em.takeaways_block(list("abcde"), date(2026, 12, 9), ""))
    assert again.count(tt.TAKEAWAYS_HEADER) == 1 and again.endswith(BODY)
    assert em.parse_task(_task(out))["has_takeaways"]


def test_exactly_five_takeaways_or_nothing_is_written():
    with pytest.raises(SystemExit):
        em.takeaways_block(["one", "two", "three", "four"], date(2026, 12, 8), "")
    with pytest.raises(SystemExit):
        em.with_takeaways("legacy body with no generated block\n" + KEY, "x")


def test_a_name_that_says_nothing_gets_ticker_year_and_event():
    url = "https://s203.q4cdn.com/636242992/files/doc_events/2026/Dec/08/Press-Release.pdf"
    assert em.filed_name(url, "jnj", "2026-12-08", "2026 Enterprise Business Review") == \
        "JNJ 2026 2026 Enterprise Business Review press release.pdf"
    kept = "https://s202.q4cdn.com/498171784/files/content_files/Avantor-2026-Investor-Day.pdf"
    assert em.filed_name(kept, "AVTR", "2026-12-08", "Avantor Investor Day") == "Avantor-2026-Investor-Day.pdf"
