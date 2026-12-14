import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transcript_bench as tb
import transcript_quality as tq


def _blocks(n, names=("Ann Lee", "Bo Ray"), extra=""):
    return [{"t": i * 60, "speaker": names[i % len(names)],
             "text": " ".join("abcdefghijklmnop"[i] + "abcdefghijklmnopqrst"[k] + "word" for k in range(20))
                     + f" grew {i + 3}% to ${i + 1}.5 billion.{extra}"} for i in range(n)]


def test_an_identical_transcript_scores_one_on_every_measure():
    r = tq.score(_blocks(12), _blocks(12))
    assert r["word_accuracy"] == r["words_found"] == r["numbers_found"] == r["speaker_accuracy"] == 1.0
    assert r["ref_speakers"] == r["own_speakers"] == 2 and r["ref_numbers"] == 24


def test_extra_words_lower_word_accuracy_but_not_words_found():
    r = tq.score(_blocks(12, extra=" thank them thank them"), _blocks(12))
    assert r["extra"] == 48 and r["missed"] == 0 and r["words_found"] == 1.0
    assert r["word_accuracy"] == round(1 - 48 / r["ref_words"], 4) < 1


def test_unnamed_voices_score_zero_on_names_and_show_what_naming_could_reach():
    own = _blocks(12, names=("Speaker 1", "Speaker 2"))
    r = tq.score(own, _blocks(12))
    assert r["speaker_accuracy"] == 0.0 and r["speaker_ceiling"] == 1.0
    merged = tq.score(_blocks(12, names=("Speaker 1",)), _blocks(12))
    assert merged["speaker_ceiling"] == 0.5                      # two people in one voice: half at best
    assert tq.best_names(own, _blocks(12)) == {"Speaker 1": "Ann Lee", "Speaker 2": "Bo Ray"}


def test_a_title_after_the_name_and_capitals_do_not_make_a_different_person():
    r = tq.score(_blocks(12, names=("ann lee (CEO)", "Bo Ray")), _blocks(12))
    assert r["speaker_accuracy"] == 1.0


def test_no_speaker_labels_means_no_speaker_score_not_zero():
    r = tq.score(_blocks(12, names=("",)), _blocks(12))
    assert r["speaker_accuracy"] is None and r["speaker_ceiling"] is None and r["own_speakers"] == 0


def test_numbers_are_compared_without_thousands_commas_and_a_wrong_one_is_missed():
    ref = [{"t": 0, "speaker": "A", "text": "x " * 250 + "revenue of $1,250 million and 12.5% margin"}]
    own = [{"t": 0, "speaker": "A", "text": "x " * 250 + "revenue of 1250 million and 12.6 percent margin"}]
    r = tq.score(own, ref)
    assert r["ref_numbers"] == 2 and r["numbers_found"] == 0.5


def test_the_log_is_appended_and_the_report_is_per_model_with_one_row_per_event(tmp_path):
    log = tmp_path / "q.jsonl"
    base = {"ticker": "AAA", "event_date": "2026-01-01", "made_by": "Whisper (m1) on Mac; 2.0 min for 4.0 hours of audio",
            "speakers": "none", "note": "", "ref_words": 1000, "word_accuracy": 0.90, "numbers_found": 0.80,
            "speaker_accuracy": None, "speaker_ceiling": None}
    tq.append_log(base, log)
    tq.append_log(dict(base, word_accuracy=0.92), log)                       # same event scored again: newest counts
    tq.append_log(dict(base, ticker="BBB", ref_words=3000, word_accuracy=0.96, made_by="Whisper (m1) on Mac; 3.0 min for 3.0 hours of audio",
                       speakers="sherpa; 5 voices; 4 named by Claude", speaker_accuracy=0.8, speaker_ceiling=0.9), log)
    tq.append_log(dict(base, made_by="Parakeet (m2) on Mac; 1.0 min for 4.0 hours of audio", word_accuracy=0.5, note="bench"), log)
    rows = tq.read_log(log)
    assert len(rows) == 4
    text = tq.summary(rows)
    assert len(text) == 2
    assert "Whisper (m1) - transcripts filed\n  2 events, 4,000 reference words: word accuracy 95.0%" in text[0]   # (0.92*1000 + 0.96*3000) / 4000
    assert "0.75 min per hour of audio" in text[0] and "speakers, 1 events with names: 80.0%" in text[0]
    assert "lowest: AAA 2026-01-01 at 92.0%" in text[0]
    assert text[1].startswith("Parakeet (m2) - model test on held recordings") and "speakers," not in text[1]


def test_our_silence_notes_are_neither_words_nor_a_speaker():
    own = _blocks(12, names=("",)) + [{"t": 999, "speaker": "(no speech)", "text": "thank you heard 9 times"}]
    r = tq.score(own, _blocks(12))
    assert r["extra"] == 0 and r["speaker_accuracy"] is None and r["own_speakers"] == 0


def test_score_files_reads_how_ours_was_made_from_its_own_header(tmp_path):
    body = "\n".join(f"[00:{i:02d}:00] {b['speaker']}\n{b['text']}\n" for i, b in enumerate(_blocks(12)))
    (tmp_path / "ref.txt").write_text(body, encoding="utf-8")
    (tmp_path / "own.txt").write_text("T D - x\nMade by: Whisper (m) on Mac\nSpeakers: sherpa; 2 voices\n\n" + body, encoding="utf-8")
    row = tq.score_files(tmp_path / "own.txt", tmp_path / "ref.txt", "T", "2026-01-01", today=date(2026, 1, 2))
    assert row["made_by"] == "Whisper (m) on Mac" and row["speakers"] == "sherpa; 2 voices" and row["scored"] == "2026-01-02"


def test_srt_output_of_another_engine_becomes_the_same_segments():
    srt = "1\n00:00:01,000 --> 00:00:04,500\nHello there.\nSecond line.\n\n2\n01:00:05,000 --> 01:00:09,000\nAfter the hour.\n"
    assert tb.parse_srt(srt) == [(1, 4, "Hello there. Second line."), (3605, 3609, "After the hour.")]
    assert "parakeet-mlx audio.bin --model org/m" in tb.engine_command("parakeet", "org/m", "run.m.srt")


def test_a_spelling_variant_is_the_same_person_but_a_first_name_alone_is_not():
    assert tq.same_person("Brian Van Wagner", "Brian Van Wagener (CFO)")
    assert not tq.same_person("Nitsa", "Nitsa Zuppas") and not tq.same_person("David Larsen", "David Windley")
    assert not tq.same_person("", "Ann Lee") and not tq.same_person("Speaker 3", "Ann Lee")


def test_differences_of_style_are_not_counted_as_errors_and_the_raw_figure_is_kept():
    ref = [{"t": 0, "speaker": "A", "text": "filler " * 250 + "It is true that we are on track for six billion. We will not stop."}]
    own = [{"t": 0, "speaker": "A", "text": "filler " * 250 + "And, you know, it's true that we're on track for 6 billion. Um, we won't stop."}]
    r = tq.score(own, ref)
    assert r["word_accuracy"] == 1.0 and r["raw_word_accuracy"] < 1.0
    # "were" and "well" stay words unless an apostrophe was written
    assert tq.words([{"speaker": "", "text": "We were well. We're well; we'll go."}])[0] == \
        "we were well we are well we will go".split()
    # a real mishearing still counts
    wrong = tq.score([dict(own[0], text=own[0]["text"].replace("track", "truck"))], ref)
    assert wrong["substituted"] == 1


def test_a_year_said_short_is_the_same_year_but_another_two_digit_number_is_not():
    ref = [{"t": 0, "speaker": "A", "text": "x " * 250 + "in 2026 and 2028 we grow 2030 units"}]
    own = [{"t": 0, "speaker": "A", "text": "x " * 250 + "in 26 and 28 we grow 31 units"}]
    r = tq.score(own, ref)
    assert r["ref_numbers"] == 3 and r["numbers_found"] == round(2 / 3, 4) and r["substituted"] == 1


def test_the_reading_view_saved_before_time_stamps_is_still_a_reference():
    text = ("Investor Day 2026 \u2013 December 1, 2026\n\nKerri Joseph\n\nSVP of Investor Relations, IQVIA\n\n"
            "Thank you. Good morning, everyone.\n\nSecond paragraph of hers.\n\nAri Bousbib\n\nChairman and CEO, IQVIA\n\n"
            "Good morning. It is great to see you all.\n\nAnalyst\n\nA question without a title line?\n")
    got = tq.parse(text)
    assert [(b["speaker"], b["text"][:12]) for b in got] == [("Kerri Joseph", "Thank you. G"), ("Kerri Joseph", "Second parag"),
        ("Ari Bousbib", "Good morning"), ("Analyst", "A question w")]


def test_mlx_audio_json_is_read_as_timed_segments_and_empty_ones_are_dropped():
    text = '{"text": "x", "segments": [{"text": " Hello  there. ", "start": 0.0, "end": 33.7}, {"text": "", "start": 34, "end": 35}, {"text": "After the hour.", "start": 3605.4, "end": 3609.9}]}'
    assert tb.parse_mlxaudio(text) == [(0, 33, "Hello there."), (3605, 3609, "After the hour.")]


def test_the_mlx_audio_command_asks_cohere_for_a_clean_transcript_and_removes_its_copy():
    cmd = tb.engine_command("mlxaudio", "mlx-community/cohere-transcribe-2.0-bf16", "run.cohere-transcribe-2.0-bf16.json")
    assert "--output-path run.cohere-transcribe-2.0-bf16 --format json" in cmd
    assert "'{\"transcript_mode\": \"clean\"}'" in cmd and "rm -f bench16k.wav" in cmd
    assert "transcript_mode" not in tb.engine_command("mlxaudio", "mlx-community/Qwen3-ASR-1.7B-bf16", "run.q.json")


# --- a transcript the company posts (JP 2026-12-14) -------------------------------------
def _speech(i, n=30):
    return " ".join(f"p{i}w{k}" for k in range(n)) + f" grew {i + 3}% to ${i + 1}.5 billion."


def _company_pages(n=12):
    return [["Humana Inc. (HUM)", "Corrected Transcript", f"{i + 1}", "Ann Lee", "Chief Executive Officer, Humana",
             "[00:%02d:15]" % i, " ".join(_speech(i).split()[:15]), " ".join(_speech(i).split()[15:]),
             "Copyright 2001-2026 FactSet"] for i in range(n)]


def test_a_company_pdf_keeps_the_speech_and_drops_headers_labels_page_numbers_and_clock_times():
    blocks, dropped = tq.company_blocks(_company_pages())
    assert [b["text"] for b in blocks] == [_speech(i) for i in range(12)]
    assert all(b["speaker"] == "" for b in blocks)
    assert dropped["ann lee"] == 12 and dropped["#"] == 12 and dropped["humana inc. (hum)"] == 12
    assert dropped["[#:#:#]"] == 12 and dropped["chief executive officer, humana"] == 12


def test_a_line_said_twice_or_a_long_line_that_recurs_is_speech_not_a_header():
    long_line = "we will keep saying this long sentence because it matters to every one of our many stakeholders"
    pages = [["Thank you.", long_line, _speech(i)] for i in range(2)] + [[long_line, _speech(2)]] + \
        [[" ".join(f"q{i}w{k}x" for k in range(20))] for i in range(7)]
    blocks, dropped = tq.company_blocks(pages)
    assert blocks[0]["text"].startswith("Thank you. " + long_line) and not dropped      # on 3 pages of 10: said, not printed


def test_a_long_notice_printed_on_most_pages_is_a_footer_whatever_its_length():
    notice = "2026 LSEG. All rights reserved. Republication or redistribution of LSEG content, including by framing, is prohibited without consent"
    pages = [[" ".join(f"s{i}w{k}x" for k in range(20)), notice] for i in range(10)]
    blocks, dropped = tq.company_blocks(pages)
    assert len(blocks) == 10 and not any("LSEG" in b["text"] for b in blocks) and sum(dropped.values()) == 10
    few = [[" ".join(f"s{i}w{k}x" for k in range(20))] + ([notice] if i < 3 else []) for i in range(10)]
    assert sum("LSEG" in b["text"] for b in tq.company_blocks(few)[0]) == 3              # on 3 pages of 10: kept


def test_a_clock_time_inside_a_kept_line_is_not_left_as_three_numbers():
    blocks, _ = tq.company_blocks([["Break [01:25:24] and then we resume at 2 pm with 14 people"]])
    assert blocks[0]["text"] == "Break and then we resume at 2 pm with 14 people"
    blocks, dropped = tq.company_blocks([["7", "Page 7 of 98 is said aloud here", "- 12 -"]])
    assert blocks[0]["text"] == "Page 7 of 98 is said aloud here" and sum(dropped.values()) == 2    # a bare page number, once


def test_a_session_the_recording_does_not_hold_is_measured_as_a_missing_stretch():
    ref = [{"t": 0, "speaker": "", "text": _speech(i, 60)} for i in range(12)]
    own = ref[:4] + ref[8:]                                   # four blocks, about 260 words, absent
    got = tq.missing_stretches(own, ref)
    assert 230 <= got["longest_missing_stretch"] <= 280 and got["missing_stretch_words"] == got["longest_missing_stretch"]
    assert got["longest_missing_starts"].startswith("p4w0 p4w1")
    assert tq.missing_stretches(ref, ref) == {"missing_stretch_words": 0, "longest_missing_stretch": 0, "longest_missing_starts": ""}
    one_word_off = [dict(b, text=b["text"].replace("w7 ", "x7 ")) for b in ref]
    assert tq.missing_stretches(one_word_off, ref)["longest_missing_stretch"] == 0
    a_sentence_short = [dict(ref[0], text=" ".join(ref[0]["text"].split()[40:]))] + ref[1:]
    assert tq.missing_stretches(a_sentence_short, ref)["missing_stretch_words"] == 0       # 40 words: not a session


def test_company_rows_are_reported_apart_and_never_mixed_into_a_models_average(tmp_path):
    log = tmp_path / "q.jsonl"
    base = {"ticker": "HUM", "event_date": "2026-12-10", "ref_words": 1000, "numbers_found": 0.9,
            "speakers": "none", "speaker_accuracy": None}
    tq.append_log(dict(base, reference="Fiscal.ai (Quartr)", made_by="Whisper (m) on Mac; 1.0 min for 2.0 hours of audio", word_accuracy=0.96, note=""), log)
    tq.append_log(dict(base, reference=tq.COMPANY_REFERENCE, made_by="Whisper (m) on Mac; 1.0 min for 2.0 hours of audio", word_accuracy=0.50, note="company", longest_missing_stretch=0), log)
    tq.append_log(dict(base, reference=tq.COMPANY_REFERENCE, made_by="Fiscal.ai (Quartr) transcript", word_accuracy=0.40, note="company", longest_missing_stretch=5877), log)
    out = "\n".join(tq.summary(tq.read_log(log)))
    assert "1 events, 1,000 reference words: word accuracy 96.0%" in out and "Fiscal.ai (Quartr) transcript -" not in out
    assert "HUM 2026-12-10: ours 50.0% / 90.0%, Fiscal.ai's 40.0% / 90.0%; 5,877 company words in a row absent from the recording" in out
    assert "all 1 events: ours 50.0% / 90.0%, Fiscal.ai's 40.0% / 90.0%" in out
