import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transcribe_audio as ta

LOG = """Detected language: English
[00:07.000 --> 00:12.000]  Welcome to the review.
[59:58.000 --> 60:03.000]  Before the hour.
[01:00:01.000 --> 01:00:05.000]  After the hour.
[01:28:51.000 --> 01:29:21.000]  Thank you.
[01:29:21.000 --> 01:29:51.000]  Thank you.
[01:29:51.000 --> 01:30:21.000]  thank you.
[01:30:21.000 --> 01:30:30.000]  We are back.
"""


def test_the_first_hour_uses_a_shorter_time_stamp_and_is_not_lost():
    rows = ta.parse_log(LOG)
    assert rows[0] == ("00:00:07", "Welcome to the review.") and rows[1][0] == "00:59:58"
    assert rows[2] == ("01:00:01", "After the hour.") and len(rows) == 7


def test_a_run_of_one_repeated_line_is_collapsed_with_its_count_never_dropped():
    out = ta.collapse_repeats(ta.parse_log(LOG))
    assert len(out) == 5
    assert out[3].startswith("[01:28:51] Thank you.") and "repeated 3 times to 01:29:51" in out[3]
    assert out[4] == "[01:30:21] We are back."
    two = ta.collapse_repeats([("00:00:01", "Yes."), ("00:00:02", "Yes."), ("00:00:03", "No.")])
    assert two == ["[00:00:01] Yes.", "[00:00:02] Yes.", "[00:00:03] No."]
