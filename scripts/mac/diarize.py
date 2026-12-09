"""Runs ON the Mac Studio: who spoke when, for one audio file.

    venv/bin/python diarize.py AUDIO OUT_JSON [--threshold 0.5] [--embedding MODEL.onnx]

Copied to ~/work/event_transcribe/ by scripts/transcribe_audio.py. Uses sherpa-onnx
(pyannote segmentation 3.0 + a speaker-embedding model, both open downloads from the
k2-fsa GitHub releases, no account needed). Output: [{"start": s, "end": s, "speaker": n}].
Speakers are numbers, not names; scripts/speaker_names.py names them afterwards.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import sherpa_onnx

HERE = Path(__file__).resolve().parent
SEGMENTATION = HERE / "models" / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMBEDDING = HERE / "models" / "nemo_en_titanet_large.onnx"


def load_16k_mono(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio"); ap.add_argument("out")
    ap.add_argument("--threshold", type=float, default=0.85)
    ap.add_argument("--embedding", default=str(EMBEDDING))
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--provider", default="cpu")
    args = ap.parse_args()
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEGMENTATION)),
            num_threads=args.threads),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=args.embedding, num_threads=args.threads,
                                                          provider=args.provider),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=args.threshold),
        min_duration_on=0.3, min_duration_off=0.5)
    if not config.validate():
        raise SystemExit("diarization config did not validate (model files missing?)")
    sd = sherpa_onnx.OfflineSpeakerDiarization(config)
    audio = load_16k_mono(args.audio)
    began = time.time()
    result = sd.process(audio).sort_by_start_time()
    rows = [{"start": round(r.start, 2), "end": round(r.end, 2), "speaker": int(r.speaker)} for r in result]
    Path(args.out).write_text(json.dumps({
        "audio_seconds": round(len(audio) / 16000, 1), "run_seconds": round(time.time() - began, 1),
        "segmentation": SEGMENTATION.parent.name, "embedding": Path(args.embedding).name,
        "threshold": args.threshold, "speakers": len({r["speaker"] for r in rows}), "segments": rows}))
    print(f"{len(rows)} segments, {len({r['speaker'] for r in rows})} speakers, "
          f"{time.time() - began:.0f}s for {len(audio) / 16000 / 3600:.2f} h")
    return 0


if __name__ == "__main__":
    sys.exit(main())
