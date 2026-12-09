import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import refresh_last_held as rl

BODY = "- Company: X\n- Last held: 2024-12-13 (R&D Day), 2.0 years earlier\n- Why: y\n\nanalyst-days key: T|investor_day|2026-12-10|"


def test_a_deeper_history_replaces_the_line_and_only_that_line():
    out = rl.replacement(BODY, "- Last held: 2024-12-13 (R&D Day), 2.0 years earlier. Before that: 2021-07-12")
    assert out == BODY.replace("2.0 years earlier", "2.0 years earlier. Before that: 2021-07-12")


def test_a_line_naming_an_older_date_or_none_never_replaces_a_known_date():
    assert rl.replacement(BODY, "- Last held: 2021-07-12 (Investor Day), 5.4 years earlier") is None
    assert rl.replacement(BODY, "- Last held: none found back to 2021-04 (31 dated company events checked, Fiscal.ai list)") is None
    assert rl.replacement(BODY, "- Last held: 2024-12-13 (R&D Day), 2.0 years earlier") is None      # unchanged


def test_none_on_record_is_replaced_and_a_task_without_the_line_is_left_alone():
    none = BODY.replace("2024-12-13 (R&D Day), 2.0 years earlier", "none on record \\(records start 2024-11; x\\)")
    assert "- Last held: 2021-12-15 (Investor Day)" in rl.replacement(none, "- Last held: 2021-12-15 (Investor Day), 5.0 years earlier")
    assert rl.replacement("- Company: X\n", "- Last held: 2021-12-15 (Investor Day), 5.0 years earlier") is None


def test_none_says_how_far_back_the_companys_own_event_list_goes(tmp_path):
    import json
    from src.outputs import ticktick as tt
    row = {"ticker": "WAY", "start_date": "2026-08-25"}
    assert "none on record (records start 2024-11" in tt._last_held_line(row, [])
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"coverage": {"WAY": {"since": "2023-10-16", "events": 29}}}), encoding="utf-8")
    assert tt.event_list_coverage("WAY", path) == {"since": "2023-10-16", "events": 29}
    assert tt.event_list_coverage("ZZZ", path) is None
    line = tt._last_held_line(row, [], tt.event_list_coverage("WAY", path))
    assert line == "- Last held: none found back to 2023-10 (29 dated company events checked, Fiscal.ai list)"
    assert tt._last_held_line(row, [("2025-08-14", "investor_day")], {"since": "2023-10-16", "events": 29}).startswith("- Last held: 2025-08-14")
