"""Try another speech-to-text model on recordings we already hold, and log how it does.

    python scripts/transcript_bench.py list                          # recordings that can be used
    python scripts/transcript_bench.py run --engine whisper --model mlx-community/whisper-large-v3-mlx [--events T_DATE ...]
    python scripts/transcript_bench.py run --engine parakeet --model mlx-community/parakeet-tdt-0.6b-v3
    python scripts/transcript_bench.py run --engine mlxaudio --model mlx-community/cohere-transcribe-2.0-bf16
    python scripts/transcript_quality.py report                      # every model side by side

JP 2026-12-09: "at some cadence it would be good to see if there is a newer model or
better workflow we can try so we can improve our own transcription if the quality is
not 100% vs fiscal.ai." The quarterly interactive job `transcription-model-review`
runs this for whatever is new, on the SAME recordings (kept on the Mac Studio under
~/work/event_transcribe/) and against the SAME Fiscal.ai transcripts, so models are
compared on equal terms. A model replaces `transcribe_audio.MODEL` only when it is
better on the whole set, never on one event.

Rows go to exports/transcription_quality.jsonl with note "bench"; they do not touch
the transcript filed in the company folder.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import transcribe_audio as ta          # noqa: E402
import transcript_quality as tq        # noqa: E402

MANIFESTS = ROOT / "exports" / "event_materials"
# The default set: short and long days, a foreign accent, a payer, a tools company.
DEFAULT_SET = ("VEEV_2026-11-05", "WAY_2026-08-25", "COH.AX_2026-11-13", "CI_2026-09-30", "RVTY_2026-11-13")
_SRT = re.compile(r"(\d\d):(\d\d):(\d\d)[,.]\d+ --> (\d\d):(\d\d):(\d\d)[,.]\d+")


def parse_srt(text: str) -> list[tuple[int, int, str]]:
    rows, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        m = _SRT.match(lines[i].strip())
        if not m:
            i += 1
            continue
        g = [int(x) for x in m.groups()]
        body, i = [], i + 1
        while i < len(lines) and lines[i].strip():
            body.append(lines[i].strip())
            i += 1
        if body:
            a, b = g[0] * 3600 + g[1] * 60 + g[2], g[3] * 3600 + g[4] * 60 + g[5]
            rows.append((a, max(a, b), " ".join(body)))
    return rows


def parse_mlxaudio(text: str) -> list[tuple[int, int, str]]:
    """mlx-audio's `--format json`: {"text": ..., "segments": [{"text", "start", "end"}]}."""
    rows = []
    for seg in json.loads(text).get("segments", []):
        body = " ".join(str(seg.get("text", "")).split())
        if body:
            a = int(float(seg.get("start") or 0))
            rows.append((a, max(a, int(float(seg.get("end") or a))), body))
    return rows


# mlx-audio (installed 2026-12-11 from GitHub into its own environment on the Mac, because
# Cohere Transcribe 2 support was merged on 2026-12-07 and was not in a released version).
MLXAUDIO_PYTHON = "$HOME/work/event_transcribe/venv_mlxaudio/bin/python"
ENGINE_LABELS = {"whisper": "Whisper", "parakeet": "Parakeet", "mlxaudio": "mlx-audio"}


def references() -> dict:
    """event folder name -> path of the Fiscal.ai transcript filed for it."""
    out = {}
    for path in sorted(MANIFESTS.glob("*_20*.json")):
        m = json.loads(path.read_text(encoding="utf-8"))
        ref = [o for o in m["materials"] if o["kind"] == "transcript" and o["status"] == "filed"
               and "fiscal.ai" in o["source"].lower() and o["file"].lower().endswith(".txt")]
        if ref and m.get("folder"):
            out[f"{m['ticker']}_{m['start']}"] = Path.home() / m["folder"] / ref[-1]["file"]
    return out


def engine_command(engine: str, model: str, out: str, prompt: str = "") -> str:
    q = shlex.quote
    if engine == "whisper":
        # A prompt only reaches past the first 30 seconds when each window is also given the
        # text before it, so the two are switched on together (variant "prompted").
        extra = f"--condition-on-previous-text True --initial-prompt {q(prompt)}" if prompt \
            else "--condition-on-previous-text False"
        return (f"mlx_whisper audio.bin --model {q(model)} --language en {extra} "
                f"--output-format txt --output-dir . --verbose True > {q(out)} 2>&1")
    if engine == "parakeet":
        return (f"parakeet-mlx audio.bin --model {q(model)} --output-format srt --output-dir . "
                f"--output-template {q(out[:-4])} > {q(out)}.stdout 2>&1")
    if engine == "mlxaudio":
        # It reads by file extension, and the recording is kept as audio.bin: hand it a
        # 16 kHz mono copy and remove the copy afterwards (0.8 GB for a 7-hour day).
        kwargs = ' --gen-kwargs \'{"transcript_mode": "clean"}\'' if "cohere" in model.lower() else ""
        return (f"ffmpeg -loglevel error -y -i audio.bin -ar 16000 -ac 1 bench16k.wav && "
                f"{MLXAUDIO_PYTHON} -m mlx_audio.stt.generate --model {q(model)} --audio bench16k.wav "
                f"--output-path {q(out[:-5])} --format json --language en{kwargs} > {q(out)}.stdout 2>&1; "
                f"rc=$?; rm -f bench16k.wav; test $rc -eq 0")
    raise SystemExit(f"unknown engine: {engine}")


def run_one(event: str, engine: str, model: str, ref: Path, force: bool = False, prompt: str = "") -> dict:
    q = shlex.quote
    folder = f"{ta.REMOTE_ROOT}/{event}"
    out = ta.log_name(model) if engine == "whisper" else \
        f"run.{ta.model_slug(model)}.{'json' if engine == 'mlxaudio' else 'srt'}"
    if prompt:
        out = f"run.{ta.model_slug(model)}.prompted.log"
    have = ta.ssh(f"cat {q(folder)}/{q(out)}.seconds 2>/dev/null", check=False).strip()
    if force or not have.isdigit():
        ta.ssh("export PATH=/opt/homebrew/bin:$HOME/.local/bin:$PATH; set -e; "
               f"cd {q(folder)}; s=$(date +%s); {engine_command(engine, model, out, prompt)}; "
               f"echo $(( $(date +%s) - s )) > {q(out)}.seconds")
        have = ta.ssh(f"cat {q(folder)}/{q(out)}.seconds").strip()
    text = ta.ssh(f"cat {q(folder)}/{q(out)}", timeout=600)
    segs = {"whisper": ta.parse_segments, "parakeet": parse_srt, "mlxaudio": parse_mlxaudio}[engine](text)
    if len(segs) < 20:
        raise SystemExit(f"{event}: only {len(segs)} lines from {model}")
    hours = float(ta.ssh(f"cat {q(folder)}/duration.txt").split()[0]) / 3600
    diar = json.loads(ta.ssh(f"cat {q(folder)}/speakers.json 2>/dev/null", check=False) or "{}")
    blocks, how = ta.build(segs, diar, {})
    ticker, day = event.rsplit("_", 1)
    label = ENGINE_LABELS[engine]
    return {"scored": date.today().isoformat(), "ticker": ticker, "event_date": day,
            "reference": "Fiscal.ai (Quartr)",
            "made_by": f"{label} ({model}{', prompted with names and carrying context' if prompt else ''}) "
                       f"on Jasons-Mac-Studio; {int(have) / 60:.1f} min for {hours:.1f} hours of audio",
            "speakers": how, **tq.score(blocks, tq.parse(ref.read_text(encoding="utf-8"))),
            "own_file": "", "ref_file": ref.name, "note": "bench"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("--engine", required=True, choices=sorted(ENGINE_LABELS))
    r.add_argument("--model", required=True)
    r.add_argument("--events", nargs="*", default=list(DEFAULT_SET))
    r.add_argument("--prompt", nargs="*", default=[], metavar="EVENT=TEXT",
                   help='whisper only: names to prime the model with, e.g. "VEEV_2026-11-05=Veeva Systems, Vault, Crossix"')
    r.add_argument("--force", action="store_true", help="run again even when the Mac already holds this model's output")
    args = ap.parse_args(argv)
    refs = references()
    if args.cmd == "list":
        held = set(ta.ssh(f"cd {ta.REMOTE_ROOT} && ls -d */audio.* 2>/dev/null | cut -d/ -f1", check=False).split())
        for ev in sorted(refs):
            print(f"{ev:22} {'recording on the Mac' if ev in held else 'NO recording on the Mac'}"
                  f"{'   [default set]' if ev in DEFAULT_SET else ''}")
        return 0
    for ev in args.events:
        if ev not in refs:
            print(f"{ev}: no Fiscal.ai transcript filed, skipped")
            continue
        began = time.time()
        prompts = dict(p.split("=", 1) for p in args.prompt)
        if args.prompt and ev not in prompts:
            continue
        row = run_one(ev, args.engine, args.model, refs[ev], args.force, prompts.get(ev, ""))
        tq.append_log(row)
        print(f"{ev}: word accuracy {row['word_accuracy']:.1%}, numbers found {row['numbers_found']:.1%} "
              f"({time.time() - began:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
