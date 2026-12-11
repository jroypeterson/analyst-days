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
