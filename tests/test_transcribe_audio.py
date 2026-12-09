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


# --- speakers (JP 2026-12-09: "enrich it with speaker if possible") ---------------------
SEGS = [(0, 5, "Welcome."), (5, 9, "I hand over to Ann."), (10, 20, "Thanks, Bo."), (20, 30, "Growth was 5%."),
        (31, 33, "Thank you."), (33, 35, "Thank you."), (35, 37, "Thank you."), (40, 45, "A question?")]
TURNS = [{"start": 0, "end": 9.5, "speaker": 7}, {"start": 9.5, "end": 30, "speaker": 2},
         {"start": 39, "end": 46, "speaker": 7}]


def test_each_line_takes_the_speaker_who_talks_for_most_of_it_and_a_gap_keeps_the_last():
    raw = ta.assign_speakers(SEGS, TURNS)
    assert raw == [7, 7, 2, 2, 2, 2, 2, 7]
    assert ta.assign_speakers([(0, 4, "x")], []) == [""]


def test_blocks_number_speakers_by_first_appearance_and_set_silence_apart():
    blocks = ta.to_blocks(SEGS, ta.assign_speakers(SEGS, TURNS))
    assert [(b["t"], b["speaker"]) for b in blocks] == [(0, "Speaker 1"), (10, "Speaker 2"), (31, ta.NO_SPEECH), (40, "Speaker 1")]
    assert blocks[0]["text"] == "Welcome. I hand over to Ann." and "heard 3 times to 00:00:35" in blocks[2]["text"]
    named = ta.rename(blocks, {"Speaker 2": "Ann Lee", "Speaker 9": "Nobody"})
    assert [b["speaker"] for b in named] == ["Speaker 1", "Ann Lee", ta.NO_SPEECH, "Speaker 1"]
    text = "\n".join(ta.render(named))
    assert "[00:00:10] Ann Lee\nThanks, Bo. Growth was 5%." in text


def test_the_naming_sheet_shows_what_was_said_just_before_each_speakers_first_turn():
    sheet = ta.speaker_sheet(ta.to_blocks(SEGS, ta.assign_speakers(SEGS, TURNS)))
    assert "== Speaker 2: about 0 min ==" in sheet
    assert "before: ...Welcome. I hand over to Ann." in sheet and "says:   Thanks, Bo." in sheet


def test_the_scorer_reads_our_block_layout_and_skips_the_silence_note():
    import transcript_quality as tq
    blocks = ta.rename(ta.to_blocks(SEGS, ta.assign_speakers(SEGS, TURNS)), {"Speaker 2": "Ann Lee"})
    parsed = tq.parse("T D - x\nMade by: m\n\n" + "\n".join(ta.render(blocks)))
    assert [(b["t"], b["speaker"]) for b in parsed] == [(0, "Speaker 1"), (10, "Ann Lee"), (40, "Speaker 1")]
    line = tq.parse("[00:00:07] Welcome to the review.\n[01:28:51] Thank you.  [same line repeated 3 times to 01:29:51: silence or a break, not speech]\n")
    assert line == [{"t": 7, "speaker": "", "text": "Welcome to the review."}, {"t": 5331, "speaker": "", "text": "Thank you."}]


def test_the_recording_is_kept_on_the_mac_and_speakers_run_only_when_asked():
    with_speakers = ta.remote_script("work/x", "https://a.test/a.mp3")
    assert "rm " not in with_speakers and "diarize.py" in with_speakers and "ls audio.* >/dev/null 2>&1 || curl" in with_speakers
    assert "diarize.py" not in ta.remote_script("work/x", "https://a.test/a.mp3", speakers=False)
    assert ta.log_name(ta.MODEL) == "run.log" and ta.log_name("org/new-model") == "run.new-model.log"


def test_a_misheard_name_is_corrected_as_a_whole_word_and_counted():
    blocks = [{"t": 0, "speaker": "Speaker 1", "text": "Viva is growing. viva Vault revives survival."},
              {"t": 9, "speaker": ta.NO_SPEECH, "text": '"Viva" heard 3 times'}]
    fixed, notes = ta.correct(blocks, {"Viva": "Veeva", "Crossics": "Crossix"})
    assert fixed[0]["text"] == "Veeva is growing. Veeva Vault revives survival." and fixed[1] == blocks[1]
    assert notes == ["Viva -> Veeva (2)"]


def test_a_transcript_made_without_speakers_gets_no_speaker_score_rather_than_zero():
    import transcript_quality as tq
    blocks = ta.to_blocks(SEGS, [""] * len(SEGS))
    parsed = tq.parse("\n".join(ta.render(blocks)))
    assert parsed and all(b["speaker"] == "" for b in parsed)
    assert "Welcome. I hand over to Ann. Thanks, Bo. Growth was 5%." == parsed[0]["text"]
