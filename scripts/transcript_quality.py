"""Score our own transcript of an event against Fiscal.ai's, and keep the log.

    python scripts/transcript_quality.py score OWN.txt FISCAL.txt --ticker T --date D [--note N] [--no-log]
    python scripts/transcript_quality.py report

JP 2026-12-09: "lets assume the fiscal.ai is the source of truth and keep a log of how
well our model is doing on this task ... at some cadence it would be good to see if
there is a newer model or better workflow we can try so we can improve our own
transcription if the quality is not 100% vs fiscal.ai."

Fiscal.ai's text is the reference BY ASSUMPTION: it is also a machine transcript
(Quartr), so a disagreement is not always our error. Measures, all on words lowered,
stripped of punctuation and put into one style (contractions written out, "you know"
and other fillers removed, number words as digits; `raw_word_accuracy` skips that step):
- word accuracy = 1 - (substituted + missed + extra words) / reference words. The usual
  word error rate, subtracted from one. Extra words count against us, so it can be
  below the share of reference words we got right (`words_found`).
- numbers found = share of the reference's tokens that contain a digit and appear,
  identical, at the aligned place in ours.
- speaker accuracy = of the words both transcripts agree on, the share we put under the
  same person as Fiscal.ai (a spelling variant of a full name counts as the same person). `speaker_ceiling` is the same share if every one of our
  speaker groups were given its best possible name: the gap between the two is naming
  error, the gap from the ceiling to 100% is voices merged or split.
The log is `exports/transcription_quality.jsonl`, one line per (event, model, settings),
appended, never rewritten.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "exports" / "transcription_quality.jsonl"
_STAMP = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\]\s*(.*)$")
_REPEAT_NOTE = re.compile(r"\s*\[same line repeated \d+ times to [\d:]+: [^\]]*\]\s*$")
_WORD = re.compile(r"[a-z0-9]+(?:[.,'][a-z0-9]+)*")
_HEAD_KEYS = ("Made by:", "Speakers:", "Corrections:")


def parse(text: str) -> list[dict]:
    """Both layouts -> [{"t": seconds, "speaker": name or "", "text": ...}].
    Block layout (Fiscal.ai's, and ours once speakers are labelled):
        [00:01:12] Peter Gassner
        Thanks, Gunnar ...
    Line layout (ours without speakers):  [00:01:12] Thanks, Gunnar ...
    A stamped line is a block header only when the NEXT line is unstamped text."""
    lines = text.splitlines()
    out, i = [], 0
    while i < len(lines):
        m = _STAMP.match(lines[i])
        if not m:
            i += 1
            continue
        t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        body, j = [], i + 1
        while j < len(lines) and lines[j].strip() and not _STAMP.match(lines[j]):
            body.append(lines[j].strip())
            j += 1
        if body and m.group(4).strip() == "(no speech)":
            pass                                        # our note about a silence, not words
        elif body:
            out.append({"t": t, "speaker": m.group(4).strip(), "text": " ".join(body)})
        else:
            out.append({"t": t, "speaker": "", "text": _REPEAT_NOTE.sub("", m.group(4))})
        i = j
    return out or parse_article(text)


def parse_article(text: str) -> list[dict]:
    """Fiscal.ai's reading view as saved on 2026-12-08, before the time-stamped form was
    found: a name on its own line, a title line, then the paragraphs spoken. No times."""
    short = lambda p: len(p) < 90 and "\n" not in p and not p.rstrip().endswith((".", "?", "!", ":"))
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, who, i = [], "", 1 if paras and short(paras[0]) and len(paras) > 1 and short(paras[1]) and \
        len(paras) > 2 and short(paras[2]) else 0          # a title line above the first name
    while i < len(paras):
        if short(paras[i]):
            who = paras[i]
            i += 2 if i + 1 < len(paras) and short(paras[i + 1]) else 1     # skip the job title
            continue
        out.append({"t": 0, "speaker": who, "text": paras[i]})
        i += 1
    return out


# --- a transcript the COMPANY posts (JP 2026-12-11/14) --------------------------------
# Seven companies post one for their own day (FactSet, LSEG or their own typist), as a PDF
# with no time stamps. People edited it, so it is a second reference beside Fiscal.ai's
# machine transcript, for words and numbers only. No layout is assumed: a short line that
# recurs is a running header, footer or speaker label and is dropped; what is left is speech.
COMPANY_REFERENCE = "company transcript"
_RECUR_MIN, _RECUR_MAX_WORDS = 3, 12
# ... and a line of ANY length that sits on four pages in ten is a footer: LSEG prints a
# 38-word copyright notice on every page (Cigna 2026: 1,860 words read as "speech" before).
_FOOTER_PAGE_SHARE = 0.4
# FactSet and Boston Scientific print a clock time between turns ("[01:55:33]"); left in,
# each was three "numbers" we could never find (McKesson: numbers found 69% before, 2026-12-14).
_PDF_STAMP = re.compile(r"\[?\b\d{1,2}:\d\d:\d\d\b\]?")
MISSING_STRETCH = 150        # reference words in a row with nothing of ours beside them


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()).lower())


def company_blocks(pages: list[list[str]]) -> tuple[list[dict], Counter]:
    """Lines of each PDF page -> speech blocks (one per page) and the dropped lines."""
    seen = Counter(_line_key(ln) for page in pages for ln in page if ln.strip())
    exact = lambda ln: " ".join(ln.split()).lower()      # digits kept: two spoken lines differ by a number
    on_pages = Counter(key for page in pages for key in {exact(ln) for ln in page if ln.strip()})
    footer = max(_RECUR_MIN, _FOOTER_PAGE_SHARE * len(pages))
    dropped, out = Counter(), []
    for page in pages:
        keep = []
        for ln in page:
            key = _line_key(ln)
            if not key:
                continue
            if key.replace("#", "").strip(" -|/.") == "" or \
                    (seen[key] >= _RECUR_MIN and len(key.split()) <= _RECUR_MAX_WORDS) or \
                    on_pages[exact(ln)] >= footer:
                dropped[key] += 1
                continue
            keep.append(" ".join(_PDF_STAMP.sub(" ", ln).split()))
        if keep:
            out.append({"t": 0, "speaker": "", "text": " ".join(keep)})
    return out, dropped


def read_pdf_pages(path: Path) -> list[list[str]]:
    import pypdf
    return [(page.extract_text() or "").splitlines() for page in pypdf.PdfReader(str(path)).pages]


def read_reference(path: Path) -> list[dict]:
    """A reference transcript of either kind: Fiscal.ai's text file or a company's PDF."""
    if path.suffix.lower() == ".pdf":
        return company_blocks(read_pdf_pages(path))[0]
    return parse(path.read_text(encoding="utf-8"))


def missing_stretches(own_blocks: list[dict], ref_blocks: list[dict]) -> dict:
    """Long runs of the reference with no counterpart in ours: a session the recording
    does not hold, which no model can be blamed for (Boston Scientific 2025: 5,877 words)."""
    from rapidfuzz.distance import Levenshtein
    hyp, ref = words(own_blocks)[0], words(ref_blocks)[0]
    vocab = {w: n for n, w in enumerate(set(ref) | set(hyp))}
    runs = []
    for op in Levenshtein.opcodes([vocab[w] for w in ref], [vocab[w] for w in hyp]):
        gap = (op.src_end - op.src_start) - (op.dest_end - op.dest_start if op.tag == "replace" else 0)
        if op.tag in ("delete", "replace") and gap >= MISSING_STRETCH:
            runs.append((gap, " ".join(ref[op.src_start:op.src_start + 10])))
    longest = max(runs, default=(0, ""))
    return {"missing_stretch_words": sum(n for n, _ in runs), "longest_missing_stretch": longest[0],
            "longest_missing_starts": longest[1]}


def company_rows(ticker: str, day: str, company: Path, own: Path | None, fiscal: Path | None,
                 today: date | None = None) -> dict:
    """Our transcript and Fiscal.ai's, each scored against the company's own: {"own": row, "fiscal": row}."""
    ref = read_reference(company)
    base = {"scored": (today or date.today()).isoformat(), "ticker": ticker, "event_date": day,
            "reference": COMPANY_REFERENCE}
    out = {}
    for key, path in (("own", own), ("fiscal", fiscal)):
        if path is None:
            continue
        text = path.read_text(encoding="utf-8")
        blocks = [b for b in parse(text) if b["speaker"] != "(no speech)"]
        head = header(text) if key == "own" else {"made_by": "Fiscal.ai (Quartr) transcript"}
        out[key] = {**base, **head, **score(blocks, ref), **missing_stretches(blocks, ref),
                    "own_file": path.name, "ref_file": company.name, "note": "company"}
    return out


def header(text: str) -> dict:
    """`Made by:` and `Speakers:` lines from the top of one of our own transcripts."""
    out = {}
    for line in text.splitlines()[:12]:
        for key in _HEAD_KEYS:
            if line.startswith(key):
                out[key.rstrip(":").lower().replace(" ", "_")] = line[len(key):].strip()
    return out


# Differences of STYLE, not of hearing, measured on Veeva's 2026 day (2026-12-09): Fiscal.ai
# writes "it is" where the speaker said "it's" (about 200 words), drops "you know", "um" and
# sentence-opening "and"/"so" (about 600), and prints "6" for "six". Left in, they cost four
# points of "accuracy" that no better model could win back. So both sides are put into one
# style first; `raw_word_accuracy` keeps the unadjusted figure.
_CONTRACTIONS = {"its": "it is", "thats": "that is", "theres": "there is", "heres": "here is", "whats": "what is",
                 "lets": "let us", "im": "i am", "ive": "i have", "ill": "i will", "id": "i would",
                 "youre": "you are", "youve": "you have", "youll": "you will", "youd": "you would",
                 "were": "we are", "weve": "we have", "well": "we will", "wed": "we would",
                 "theyre": "they are", "theyve": "they have", "theyll": "they will", "theyd": "they would",
                 "hes": "he is", "shes": "she is", "dont": "do not", "doesnt": "does not", "didnt": "did not",
                 "cant": "can not", "cannot": "can not", "couldnt": "could not", "wouldnt": "would not",
                 "shouldnt": "should not", "wont": "will not", "isnt": "is not", "arent": "are not",
                 "wasnt": "was not", "werent": "were not", "havent": "have not", "hasnt": "has not",
                 "hadnt": "had not", "gonna": "going to", "wanna": "want to", "gotta": "got to"}
# "were" and "well" are also plain words; they are expanded only where an apostrophe was written.
_ONLY_WITH_APOSTROPHE = {"were", "well", "id", "ill", "its", "wed", "hes", "shes", "lets"}
_FILLERS = {"um", "uh", "uhm", "erm", "hmm", "mhm", "yeah", "okay", "ok", "and", "so", "like", "right"}
_NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}


def _style(tokens: list[tuple[str, bool]]) -> list[str]:
    """`(word, had_apostrophe)` -> one common style: contractions written out, number words
    as digits, fillers and "you know" removed."""
    out = []
    for w, apostrophe in tokens:
        if w in _CONTRACTIONS and (apostrophe or w not in _ONLY_WITH_APOSTROPHE):
            out += _CONTRACTIONS[w].split()
        else:
            out.append(_NUMBER_WORDS.get(w, w))
    kept, i = [], 0
    while i < len(out):
        if out[i] == "you" and i + 1 < len(out) and out[i + 1] == "know":
            i += 2
        elif out[i] in _FILLERS:
            i += 1
        else:
            kept.append(out[i])
            i += 1
    return kept


def words(blocks: list[dict], style: bool = True) -> tuple[list[str], list[str]]:
    """Normalized words and, in step, the speaker each sits under."""
    toks, who = [], []
    for b in blocks:
        text = b["text"].lower().replace("%", " percent ").replace("$", " ").replace("\u2019", "'")
        raw = []
        for w in _WORD.findall(text):
            apostrophe = "'" in w
            w = w.replace(",", "") if any(c.isdigit() for c in w) else w.replace("'", "").rstrip(".,")
            if w:
                raw.append((w, apostrophe))
        mine = _style(raw) if style else [w for w, _ in raw]
        toks += mine
        who += [b["speaker"]] * len(mine)
    return toks, who


def _name(s: str) -> str:
    """`Peter Gassner (CEO)` and `peter gassner` are one person."""
    return re.sub(r"[^a-z ]", "", re.sub(r"\(.*?\)", "", s.lower())).strip()


def same_person(a: str, b: str) -> bool:
    """Equal names, or one spelling of the same name: Whisper hears "Van Wagner" where
    Fiscal.ai prints "Van Wagener". A first name alone ("Nitsa") is not the person."""
    a, b = _name(a), _name(b)
    if not a or not b:
        return False
    if a == b:
        return True
    from rapidfuzz import fuzz
    return len(a.split()) > 1 and len(b.split()) > 1 and fuzz.ratio(a, b) >= 88


def _same_year(ref_word: str, own_word: str) -> bool:
    return len(own_word) == 2 and own_word.isdigit() and ref_word == "20" + own_word


def score(own_blocks: list[dict], ref_blocks: list[dict]) -> dict:
    from rapidfuzz.distance import Levenshtein
    own_blocks = [b for b in own_blocks if b["speaker"] != "(no speech)"]      # our silence notes are not words
    hyp, hyp_who = words(own_blocks)
    ref, ref_who = words(ref_blocks)
    if len(ref) < 200 or len(hyp) < 200:
        raise SystemExit(f"too little text to score ({len(hyp)} own / {len(ref)} reference words)")
    vocab = {w: n for n, w in enumerate(set(ref) | set(hyp))}
    ops = Levenshtein.opcodes([vocab[w] for w in ref], [vocab[w] for w in hyp])
    equal = sub = dele = ins = 0
    numbers_found = same_speaker = spoken = 0
    pair = defaultdict(Counter)                      # our label -> Fiscal's name -> agreed words
    agree = {}
    for op in ops:
        n_ref, n_hyp = op.src_end - op.src_start, op.dest_end - op.dest_start
        if op.tag == "equal":
            equal += n_ref
            for k in range(n_ref):
                r, h = op.src_start + k, op.dest_start + k
                if any(c.isdigit() for c in ref[r]):
                    numbers_found += 1
                if ref_who[r]:
                    spoken += 1
                    pair[hyp_who[h]][_name(ref_who[r])] += 1
                    key = (hyp_who[h], ref_who[r])
                    if key not in agree:
                        agree[key] = same_person(*key)
                    same_speaker += agree[key]
        elif op.tag == "replace":
            # A speaker says "26"; Fiscal.ai prints "2026". Same year, not a wrong number
            # (Humana's 2025 day: 70 of its 90 number differences were exactly this).
            years = 0
            if n_ref == n_hyp:
                years = sum(_same_year(ref[op.src_start + k], hyp[op.dest_start + k]) for k in range(n_ref))
            equal += years; numbers_found += years
            sub += min(n_ref, n_hyp) - years; dele += max(0, n_ref - n_hyp); ins += max(0, n_hyp - n_ref)
        elif op.tag == "delete":
            dele += n_ref
        else:
            ins += n_hyp
    numbers = sum(any(c.isdigit() for c in w) for w in ref)
    labelled = any(b["speaker"] for b in own_blocks)
    raw_hyp, raw_ref = words(own_blocks, style=False)[0], words(ref_blocks, style=False)[0]
    raw_vocab = {w: n for n, w in enumerate(set(raw_ref) | set(raw_hyp))}
    raw_distance = Levenshtein.distance([raw_vocab[w] for w in raw_ref], [raw_vocab[w] for w in raw_hyp])
    out = {"ref_words": len(ref), "own_words": len(hyp),
           "word_accuracy": round(1 - (sub + dele + ins) / len(ref), 4),
           "raw_word_accuracy": round(1 - raw_distance / len(raw_ref), 4),
           "words_found": round(equal / len(ref), 4),
           "substituted": sub, "missed": dele, "extra": ins,
           "ref_numbers": numbers, "numbers_found": round(numbers_found / numbers, 4) if numbers else None,
           "ref_speakers": len({_name(b["speaker"]) for b in ref_blocks if b["speaker"]}),
           "own_speakers": len({b["speaker"] for b in own_blocks if b["speaker"]}) if labelled else 0,
           "speaker_accuracy": None, "speaker_ceiling": None}
    if labelled and spoken:
        out["speaker_accuracy"] = round(same_speaker / spoken, 4)
        out["speaker_ceiling"] = round(sum(c.most_common(1)[0][1] for c in pair.values()) / spoken, 4)
    return out


def best_names(own_blocks: list[dict], ref_blocks: list[dict]) -> dict:
    """Our speaker label -> the Fiscal.ai name it most often coincides with. For
    MEASURING the ceiling and for tuning only: a transcript named this way has copied
    its answer from the reference and must never be logged as our own naming."""
    from rapidfuzz.distance import Levenshtein
    hyp, hyp_who = words(own_blocks)
    ref, ref_who = words(ref_blocks)
    vocab = {w: n for n, w in enumerate(set(ref) | set(hyp))}
    pair = defaultdict(Counter)
    for op in Levenshtein.opcodes([vocab[w] for w in ref], [vocab[w] for w in hyp]):
        if op.tag == "equal":
            for k in range(op.src_end - op.src_start):
                if ref_who[op.src_start + k]:
                    pair[hyp_who[op.dest_start + k]][ref_who[op.src_start + k]] += 1
    return {label: c.most_common(1)[0][0] for label, c in pair.items()}


def append_log(row: dict, path: Path | None = None) -> None:
    path = path or LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_log(path: Path | None = None) -> list[dict]:
    path = path or LOG
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def score_files(own: Path, ref: Path, ticker: str, day: str, note: str = "", today: date | None = None) -> dict:
    own_text = own.read_text(encoding="utf-8")
    row = {"scored": (today or date.today()).isoformat(), "ticker": ticker, "event_date": day,
           "reference": "Fiscal.ai (Quartr)", **header(own_text),
           **score(parse(own_text), parse(ref.read_text(encoding="utf-8"))),
           "own_file": own.name, "ref_file": ref.name, "note": note}
    return row


def model_of(row: dict) -> str:
    """`Whisper (org/model) on Jasons-Mac-Studio; 1.3 min for 2.3 hours` -> `Whisper (org/model)`."""
    return (row.get("made_by") or "?").split(" on ")[0]


def _minutes_per_hour(row: dict) -> float | None:
    m = re.search(r"; ([\d.]+) min for ([\d.]+) hours", row.get("made_by") or "")
    return float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) else None


def summary(rows: list[dict]) -> list[str]:
    """Per model, filed transcripts and model tests apart: events and the word-weighted
    mean of each measure. Speaker accuracy counts only transcripts whose voices were named."""
    groups, company = defaultdict(dict), defaultdict(dict)
    for r in rows:                                      # one row per event: the newest scoring
        if r.get("reference") == COMPANY_REFERENCE:
            company[(r["ticker"], r["event_date"])]["fiscal" if model_of(r).startswith("Fiscal.ai") else "own"] = r
            continue
        groups[(r.get("note") == "bench", model_of(r))][(r["ticker"], r["event_date"])] = r
    out = []
    for (bench, model), latest in sorted(groups.items()):
        rs = list(latest.values())
        def mean(key, pick=rs):
            pick = [r for r in pick if r.get(key) is not None]
            return sum(r[key] * r["ref_words"] for r in pick) / max(1, sum(r["ref_words"] for r in pick))
        speeds = [v for v in map(_minutes_per_hour, rs) if v is not None]
        line = (f"{model} - {'model test on held recordings' if bench else 'transcripts filed'}\n"
                f"  {len(rs)} events, {sum(r['ref_words'] for r in rs):,} reference words: "
                f"word accuracy {mean('word_accuracy'):.1%}, numbers found {mean('numbers_found'):.1%}")
        if speeds:
            line += f", {sum(speeds) / len(speeds):.2f} min per hour of audio"
        named = [r for r in rs if "named by" in (r.get("speakers") or "") and r.get("speaker_accuracy") is not None]
        if named:
            line += (f"\n  speakers, {len(named)} events with names: {mean('speaker_accuracy', named):.1%} of words "
                     f"under the right person (ceiling {mean('speaker_ceiling', named):.1%})")
        worst = min(rs, key=lambda r: r["word_accuracy"])
        line += f"\n  lowest: {worst['ticker']} {worst['event_date']} at {worst['word_accuracy']:.1%}"
        out.append(line)
    both = {k: v for k, v in sorted(company.items()) if "own" in v and "fiscal" in v}
    if both:
        out.append("Against the transcript the COMPANY posted (words / numbers found): ours, then Fiscal.ai's")
        for (ticker, day), v in both.items():
            o, f = v["own"], v["fiscal"]
            gap = (f"; {f['longest_missing_stretch']:,} company words in a row absent from the recording"
                   if f.get("longest_missing_stretch", 0) >= 500 else "")
            out.append(f"  {ticker} {day}: ours {o['word_accuracy']:.1%} / {o['numbers_found']:.1%}, "
                       f"Fiscal.ai's {f['word_accuracy']:.1%} / {f['numbers_found']:.1%}{gap}")
        tot = lambda k, key: sum(v[k][key] * v[k]["ref_words"] for v in both.values()) / sum(v[k]["ref_words"] for v in both.values())
        out.append(f"  all {len(both)} events: ours {tot('own', 'word_accuracy'):.1%} / {tot('own', 'numbers_found'):.1%}, "
                   f"Fiscal.ai's {tot('fiscal', 'word_accuracy'):.1%} / {tot('fiscal', 'numbers_found'):.1%}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("own"); s.add_argument("ref")
    s.add_argument("--ticker", required=True); s.add_argument("--date", required=True)
    s.add_argument("--note", default=""); s.add_argument("--no-log", action="store_true")
    sub.add_parser("report")
    args = ap.parse_args(argv)
    if args.cmd == "report":
        rows = read_log()
        print("\n".join(summary(rows)) if rows else "no scored transcripts yet")
        return 0
    row = score_files(Path(args.own), Path(args.ref), args.ticker, args.date, args.note)
    if not args.no_log:
        append_log(row)
    print(json.dumps(row, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
