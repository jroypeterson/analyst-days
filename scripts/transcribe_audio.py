"""Make our own transcript from an event's audio, on the Mac Studio.

    python scripts/transcribe_audio.py TICKER DATE AUDIO_URL [--out DIR]

JP 2026-12-08: "if there isn't a transcript then a week after the event ... we need to
create one on our own by listening to the audio. Maybe we need to move this workflow
to the Mac Studio that's always on." 2026-12-09: "See if you can direct and try it there."

Run from JRazerP. Over Tailscale SSH the Mac downloads the audio (curl; yt-dlp for a
page that is not a plain file), runs `mlx_whisper` (large-v3-turbo, installed with
`uv tool install --python 3.12 mlx-whisper`), and the text comes back here. Measured
2026-12-09 on J&J's Enterprise Business Review: 7.1 hours of audio in 4.3 minutes.

The result has time stamps and NO speaker names. Whisper also repeats a short line
("Thank you.") through silences such as breaks; runs of an identical line are
collapsed to one with a count, never silently dropped.
File the result with:
    python scripts/event_materials.py add T DATE --kind transcript --file <txt> \
        --source "own transcript (Whisper, Mac Studio)"
"""
from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path

MAC = "jasonmacstudio@100.81.211.23"
MODEL = "mlx-community/whisper-large-v3-turbo"
REMOTE_ROOT = "work/event_transcribe"          # under the Mac user's home, outside Dropbox
_LINE = re.compile(r"^\[(?:(\d\d):)?(\d\d):(\d\d)\.\d+ --> [\d:.]+\]\s*(.*)$")
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def collapse_repeats(lines: list[tuple[str, str]], keep: int = 2) -> list[str]:
    """`(stamp, text)` rows -> text lines; a run of more than `keep` identical texts
    becomes one line that says how many times it was heard."""
    out, i = [], 0
    while i < len(lines):
        j = i
        while j + 1 < len(lines) and lines[j + 1][1].strip().lower() == lines[i][1].strip().lower():
            j += 1
        run = j - i + 1
        if run > keep:
            out.append(f"[{lines[i][0]}] {lines[i][1]}  [same line repeated {run} times to "
                       f"{lines[j][0]}: silence or a break, not speech]")
        else:
            out += [f"[{s}] {t}" for s, t in lines[i:j + 1]]
        i = j + 1
    return out


def parse_log(text: str) -> list[tuple[str, str]]:
    """Whisper prints `[MM:SS.mmm --> ...]` for the first hour and `[HH:MM:SS.mmm --> ...]`
    after it. Reading only the second form lost J&J's first hour on 2026-12-09."""
    rows = []
    for m in map(_LINE.match, text.splitlines()):
        if m and m.group(4).strip():
            rows.append((f"{m.group(1) or '00'}:{m.group(2)}:{m.group(3)}", m.group(4)))
    return rows


def remote_script(folder: str, url: str) -> str:
    q = shlex.quote
    return (
        "export PATH=/opt/homebrew/bin:$HOME/.local/bin:$PATH; set -e; "
        f"mkdir -p {q(folder)}; cd {q(folder)}; "
        f"curl -sS -L -f -A 'Mozilla/5.0' -o audio.bin {q(url)} "
        f"|| yt-dlp -q -x --audio-format mp3 -o 'audio.%(ext)s' {q(url)}; "
        "f=$(ls audio.* | head -1); "
        "ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 \"$f\" > duration.txt; "
        f"mlx_whisper \"$f\" --model {MODEL} --language en --condition-on-previous-text False "
        "--output-format txt --output-dir . --verbose True > run.log 2>&1; "
        "cat duration.txt; wc -c run.log"
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ticker"); ap.add_argument("date"); ap.add_argument("url")
    ap.add_argument("--out", default=".")
    ap.add_argument("--reuse", action="store_true", help="the Mac already ran this event: only fetch and format")
    args = ap.parse_args(argv)
    if not _SAFE.match(args.ticker) or not re.fullmatch(r"\d{4}-\d\d-\d\d", args.date):
        raise SystemExit("ticker/date not usable as a folder name")
    if not args.url.startswith(("https://", "http://")):
        raise SystemExit("audio URL must be http(s)")
    folder = f"{REMOTE_ROOT}/{args.ticker}_{args.date}"
    command = f"cat {shlex.quote(folder)}/duration.txt" if args.reuse else remote_script(folder, args.url)
    run = subprocess.run(["ssh", "-o", "ConnectTimeout=20", MAC, command],
                         capture_output=True, text=True, timeout=3 * 3600)
    if run.returncode:
        raise SystemExit(f"Mac Studio run failed ({run.returncode}): {run.stderr.strip()[-600:]}")
    hours = float(run.stdout.split()[0]) / 3600
    log = subprocess.run(["ssh", MAC, f"cat {shlex.quote(folder)}/run.log"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=600)
    rows = parse_log(log.stdout)
    if len(rows) < 20:
        raise SystemExit(f"only {len(rows)} transcript lines came back; see {folder}/run.log on the Mac")
    body = collapse_repeats(rows)
    head = [f"{args.ticker} {args.date} - transcript made from the event audio",
            f"Made by: Whisper ({MODEL}) on Jasons-Mac-Studio; {hours:.1f} hours of audio",
            f"Audio: {args.url}", "No speaker names. Machine transcript: check any figure against the deck.", ""]
    out = Path(args.out) / f"{args.ticker} {args.date} transcript (own, Whisper).txt"
    out.write_text("\n".join(head + body) + "\n", encoding="utf-8")
    print(f"{out}  ({len(rows)} lines heard, {len(body)} written, {hours:.1f} h of audio)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
