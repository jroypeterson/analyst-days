"""Make our own transcript from an event's audio, on the Mac Studio.

    python scripts/transcribe_audio.py TICKER DATE AUDIO_URL [--out DIR]
    python scripts/transcribe_audio.py TICKER DATE --reuse --names names.json   # put names on the speakers

JP 2026-12-08: "if there isn't a transcript then a week after the event ... we need to
create one on our own by listening to the audio." 2026-12-09: "why don't you just do a
local processing on mac studio for all of them as soon as the recording is out? And
then we can grab the official transcript later if available but no reason to wait on
it since its free to produce our own ... ideally you could enrich it with speaker."

Run from JRazerP. Over Tailscale SSH the Mac downloads the audio (curl; yt-dlp for a
page that is not a plain file), runs `mlx_whisper` (words) and `diarize.py` (who spoke
when, sherpa-onnx), and both answers come back here, where they are joined. The audio
stays on the Mac under ~/work/event_transcribe/<T>_<date>/ so a newer model can be
run against the same recording later (scripts/transcript_quality.py keeps the score).

Speakers come back as "Speaker 1", "Speaker 2" in order of first appearance. A sheet
of what each one said first, and what was said just before, is written beside the
transcript; Claude reads it with the deck's agenda and writes, for --names,
{"speakers": {"Speaker 1": "Name"}, "corrections": {"Viva": "Veeva"}}. A speaker nobody
can name keeps its number; corrections are for proper nouns the model mishears throughout.

Whisper repeats a short line ("Thank you.") through silences such as breaks; a run of
an identical line becomes one "(no speech)" entry with its count, never silently dropped.
File the result with:
    python scripts/event_materials.py add T DATE --kind own_transcript --file <txt> \
        --source "own transcript (Whisper, Mac Studio)"
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

MAC = "jasonmacstudio@100.81.211.23"
MODEL = "mlx-community/whisper-large-v3-turbo"
REMOTE_ROOT = "work/event_transcribe"          # under the Mac user's home, outside Dropbox
DIARIZE = Path(__file__).resolve().parent / "mac" / "diarize.py"
# Tuned 2026-12-09 on Veeva's 2026 day against Fiscal.ai's 22 speakers: 0.5 heard 76 voices,
# 0.7 39, 0.85 26 (98% of words under one person), 1.0 15 (voices merged, 92%).
DIAR_THRESHOLD = 0.85
NO_SPEECH = "(no speech)"
BLOCK_SECONDS = 75                              # a long turn is cut into readable blocks
_LINE = re.compile(r"^\[(?:(\d\d):)?(\d\d):(\d\d)\.\d+ --> (?:(\d\d):)?(\d\d):(\d\d)\.\d+\]\s*(.*)$")
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def stamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def parse_segments(text: str) -> list[tuple[int, int, str]]:
    """Whisper prints `[MM:SS.mmm --> ...]` for the first hour and `[HH:MM:SS.mmm --> ...]`
    after it. Reading only the second form lost J&J's first hour on 2026-12-09."""
    rows = []
    for m in map(_LINE.match, text.splitlines()):
        if m and m.group(7).strip():
            a = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            b = int(m.group(4) or 0) * 3600 + int(m.group(5)) * 60 + int(m.group(6))
            rows.append((a, max(a, b), m.group(7).strip()))
    return rows


def parse_log(text: str) -> list[tuple[str, str]]:
    return [(stamp(a), t) for a, _, t in parse_segments(text)]


def collapse_repeats(lines: list[tuple[str, str]], keep: int = 2) -> list[str]:
    """`(stamp, text)` rows -> text lines; a run of more than `keep` identical texts
    becomes one line that says how many times it was heard. (Line layout, no speakers.)"""
    out = []
    for i, j in _runs([t for _, t in lines]):
        if j - i + 1 > keep:
            out.append(f"[{lines[i][0]}] {lines[i][1]}  [same line repeated {j - i + 1} times to "
                       f"{lines[j][0]}: silence or a break, not speech]")
        else:
            out += [f"[{s}] {t}" for s, t in lines[i:j + 1]]
    return out


def _runs(texts: list[str]) -> list[tuple[int, int]]:
    out, i = [], 0
    while i < len(texts):
        j = i
        while j + 1 < len(texts) and texts[j + 1].strip().lower() == texts[i].strip().lower():
            j += 1
        out.append((i, j))
        i = j + 1
    return out


def assign_speakers(segs: list[tuple[int, int, str]], turns: list[dict]) -> list:
    """For each transcript line, the speaker number that talks for most of it. A line no
    turn overlaps takes the previous line's speaker (a short gap inside one answer)."""
    out, k, last = [], 0, ""
    turns = sorted(turns, key=lambda t: t["start"])
    for a, b, _ in segs:
        b = max(b, a + 1)
        while k < len(turns) and turns[k]["end"] <= a:
            k += 1
        share, n = {}, k
        while n < len(turns) and turns[n]["start"] < b:
            lap = min(b, turns[n]["end"]) - max(a, turns[n]["start"])
            if lap > 0:
                share[turns[n]["speaker"]] = share.get(turns[n]["speaker"], 0) + lap
            n += 1
        if share:
            last = max(share, key=share.get)
        out.append(last)
    return out


def to_blocks(segs: list[tuple[int, int, str]], raw: list, keep: int = 2) -> list[dict]:
    """Lines + a raw speaker id per line -> blocks {"t", "speaker", "text"}; speakers are
    renumbered "Speaker 1.." in order of first appearance."""
    number, blocks = {}, []
    for i, j in _runs([t for _, _, t in segs]):
        if j - i + 1 > keep:
            blocks.append({"t": segs[i][0], "speaker": NO_SPEECH, "text":
                           f'"{segs[i][2]}" heard {j - i + 1} times to {stamp(segs[j][0])}: '
                           "silence or a break, not speech."})
            continue
        for n in range(i, j + 1):
            a, _, text = segs[n]
            label = "" if raw[n] == "" else f"Speaker {number.setdefault(raw[n], len(number) + 1)}"
            last = blocks[-1] if blocks else None
            same = last is not None and last["speaker"] == label
            if same and a - last["t"] < BLOCK_SECONDS:
                last["text"] += " " + text
            elif (same and not last["text"].rstrip().endswith((".", "?", "!"))
                  and a - last["t"] < 2 * BLOCK_SECONDS):
                last["text"] += " " + text          # do not cut mid-sentence
            else:
                blocks.append({"t": a, "speaker": label, "text": text})
    return blocks


def rename(blocks: list[dict], names: dict) -> list[dict]:
    return [dict(b, speaker=(names.get(b["speaker"]) or b["speaker"]).strip()) for b in blocks]


def correct(blocks: list[dict], fixes: dict) -> tuple[list[dict], list[str]]:
    """Whole-word replacements for names the model mishears every time ("Viva" for Veeva:
    92 times in one Veeva day). Claude writes them beside the speaker names after reading
    the deck; each is counted and printed in the transcript's header, never applied silently."""
    notes = []
    for wrong, right in fixes.items():
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(wrong)}(?![A-Za-z0-9])", re.I)
        n = sum(len(pattern.findall(b["text"])) for b in blocks if b["speaker"] != NO_SPEECH)
        if n:
            blocks = [b if b["speaker"] == NO_SPEECH else dict(b, text=pattern.sub(right, b["text"])) for b in blocks]
            notes.append(f"{wrong} -> {right} ({n})")
    return blocks, notes


def render(blocks: list[dict]) -> list[str]:
    out = []
    for b in blocks:
        # no label at all (speakers not run) is left blank, so the scorer reports no speaker score
        out += [f"[{stamp(b['t'])}] {b['speaker']}".rstrip(), b["text"], ""]
    return out


def speaker_sheet(blocks: list[dict], per: int = 4, width: int = 260) -> str:
    """What Claude reads to put names on the numbers: for each speaker, minutes of
    speech, and for their first turns the words just before (an introduction usually
    names the next speaker) and their own opening words."""
    order, minutes = [], {}
    for n, b in enumerate(blocks):
        if not b["speaker"] or b["speaker"] == NO_SPEECH:
            continue
        if b["speaker"] not in minutes:
            order.append(b["speaker"])
        end = blocks[n + 1]["t"] if n + 1 < len(blocks) else b["t"]
        minutes[b["speaker"]] = minutes.get(b["speaker"], 0) + max(0, end - b["t"]) / 60
    out = ["Name each speaker from the introductions and the deck agenda. JSON to write:",
           '{"Speaker 1": "Full Name", ...}; leave out any you cannot name with evidence.', ""]
    for who in order:
        out.append(f"== {who}: about {minutes[who]:.0f} min ==")
        shown = 0
        for n, b in enumerate(blocks):
            if b["speaker"] != who or (n and blocks[n - 1]["speaker"] == who):
                continue
            before = blocks[n - 1]["text"][-width:] if n else ""
            out.append(f"[{stamp(b['t'])}] before: ...{before}")
            out.append(f"           says:   {b['text'][:width]}...")
            shown += 1
            if shown == per:
                break
        out.append("")
    return "\n".join(out)


def model_slug(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "_", model.split("/")[-1])


def log_name(model: str) -> str:
    return "run.log" if model == MODEL else f"run.{model_slug(model)}.log"


def remote_script(folder: str, url: str, model: str = MODEL, speakers: bool = True,
                  threshold: float = DIAR_THRESHOLD) -> str:
    q = shlex.quote
    log = q(log_name(model))
    steps = [
        "export PATH=/opt/homebrew/bin:$HOME/.local/bin:$PATH; set -e",
        f"mkdir -p {q(folder)}; cd {q(folder)}",
        # the recording is kept: a newer model is judged on the same audio later
        f"ls audio.* >/dev/null 2>&1 || curl -sS -L -f -A 'Mozilla/5.0' -o audio.bin {q(url)} "
        f"|| yt-dlp -q -x --audio-format mp3 -o 'audio.%(ext)s' {q(url)}",
        "f=$(ls audio.* | head -1)",
        "ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 \"$f\" > duration.txt",
        "s=$(date +%s)",
        f"mlx_whisper \"$f\" --model {q(model)} --language en --condition-on-previous-text False "
        f"--output-format txt --output-dir . --verbose True > {log} 2>&1",
        f"echo $(( $(date +%s) - s )) > {log}.seconds",
    ]
    if speakers:
        steps.append("[ -s speakers.json ] || ../venv/bin/python ../diarize.py \"$f\" speakers.json "
                     f"--threshold {threshold} > diarize.log 2>&1")
    steps.append("cat duration.txt")
    return "; ".join(steps)


def ssh(command: str, timeout: int = 4 * 3600, check: bool = True) -> str:
    run = subprocess.run(["ssh", "-o", "ConnectTimeout=20", MAC, command], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if run.returncode and check:
        raise SystemExit(f"Mac Studio run failed ({run.returncode}): {run.stderr.strip()[-600:]}")
    return run.stdout


def build(segs: list, diar: dict, names: dict) -> tuple[list[dict], str]:
    """Blocks and the `Speakers:` line that says how they were labelled."""
    turns = diar.get("segments") or []
    blocks = to_blocks(segs, assign_speakers(segs, turns) if turns else [""] * len(segs))
    found = len({b["speaker"] for b in blocks if b["speaker"].startswith("Speaker ")})
    if not turns:
        return blocks, "none"
    named = len([k for k, v in names.items() if v and any(b["speaker"] == k for b in blocks)])
    how = (f"sherpa-onnx ({diar['segmentation']} + {diar['embedding']}, threshold {diar['threshold']}); "
           f"{found} voices; " + (f"{named} named by Claude from the introductions" if names
                                  else "not named yet"))
    return rename(blocks, names), how


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ticker"); ap.add_argument("date"); ap.add_argument("url", nargs="?", default="")
    ap.add_argument("--out", default=".")
    ap.add_argument("--reuse", action="store_true", help="the Mac already ran this event: only fetch and format")
    ap.add_argument("--no-speakers", action="store_true")
    ap.add_argument("--names", help='JSON file {"speakers": {"Speaker 1": "Full Name"}, '
                                    '"corrections": {"Viva": "Veeva"}} (or just the speakers map)')
    ap.add_argument("--model", default=MODEL)
    args = ap.parse_args(argv)
    if not _SAFE.match(args.ticker) or not re.fullmatch(r"\d{4}-\d\d-\d\d", args.date):
        raise SystemExit("ticker/date not usable as a folder name")
    if not args.reuse and not args.url.startswith(("https://", "http://")):
        raise SystemExit("audio URL must be http(s)")
    folder = f"{REMOTE_ROOT}/{args.ticker}_{args.date}"
    q = shlex.quote
    if not args.reuse:
        if not args.no_speakers:
            subprocess.run(["scp", "-q", str(DIARIZE), f"{MAC}:{REMOTE_ROOT}/diarize.py"], check=True, timeout=120)
        ssh(remote_script(folder, args.url, args.model, not args.no_speakers))
    hours = float(ssh(f"cat {q(folder)}/duration.txt").split()[0]) / 3600
    took = ssh(f"cat {q(folder)}/{q(log_name(args.model))}.seconds 2>/dev/null", check=False).strip()
    segs = parse_segments(ssh(f"cat {q(folder)}/{q(log_name(args.model))}", timeout=600))
    if len(segs) < 20:
        raise SystemExit(f"only {len(segs)} transcript lines came back; see {folder} on the Mac")
    diar = {} if args.no_speakers else json.loads(
        ssh(f"cat {q(folder)}/speakers.json 2>/dev/null", check=False) or "{}")
    given = json.loads(Path(args.names).read_text(encoding="utf-8")) if args.names else {}
    # either {"Speaker 1": "Name"} or {"speakers": {...}, "corrections": {"Viva": "Veeva"}}
    names = given.get("speakers", given) if isinstance(given.get("speakers", {}), dict) else given
    blocks, how = build(segs, diar, names)
    blocks, fixed = correct(blocks, given.get("corrections") or {} if "speakers" in given else {})
    head = [f"{args.ticker} {args.date} - transcript made from the event audio",
            f"Made by: Whisper ({args.model}) on Jasons-Mac-Studio"
            + (f"; {int(took) / 60:.1f} min" if took.isdigit() else "") + f" for {hours:.1f} hours of audio",
            f"Speakers: {how}",
            f"Corrections: {'; '.join(fixed) if fixed else 'none'}",
            f"Audio: {args.url or '(kept on the Mac Studio)'}",
            "Machine transcript: check any figure against the deck.", ""]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{args.ticker} {args.date} transcript (own, Whisper).txt"
    path.write_text("\n".join(head + render(blocks)) + "\n", encoding="utf-8")
    print(f"{path}  ({len(segs)} lines heard, {len(blocks)} blocks, {hours:.1f} h of audio)")
    if diar.get("segments") and not names:
        sheet = out / f"{args.ticker} {args.date} speakers to name.txt"
        sheet.write_text(speaker_sheet(blocks), encoding="utf-8")
        print(f"speakers to name: {sheet}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
