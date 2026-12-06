#!/usr/bin/env python3
"""Parallel audio extraction and faster-whisper transcription for OBS livestream chunks."""
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path
from faster_whisper import WhisperModel


def extract_wav(mkv_path: Path, wav_dir: Path) -> Path:
    wav_path = wav_dir / f"{mkv_path.stem}.wav"
    if not wav_path.exists():
        subprocess.run([
            "ffmpeg", "-y", "-i", str(mkv_path),
            "-vn", "-ac", "1", "-ar", "16000",
            str(wav_path)
        ], check=True, capture_output=True)
    return wav_path


def transcribe_one(args):
    import numpy as np
    from scipy.io import wavfile
    mkv_path, wav_dir, out_dir, model_size, threads = args
    wav_path = extract_wav(mkv_path, wav_dir)
    sr, raw = wavfile.read(str(wav_path))
    audio_np = raw.astype(np.float32) / 32768.0
    model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=threads)
    segments, info = model.transcribe(
        audio_np,
        language="es",
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=400),
        word_timestamps=False,
    )
    segs = []
    for s in segments:
        words = [{"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)} for w in (s.words or [])]
        segs.append({
            "start": round(s.start, 2),
            "end": round(s.end, 2),
            "text": s.text.strip(),
            "words": words,
        })
    data = {
        "file": mkv_path.name,
        "duration": round(info.duration, 2),
        "segments": segs,
    }
    out_json = out_dir / f"{mkv_path.stem}.json"
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=1))

    # Build compact 60-second summary for fast topic identification
    lines = [f"=== {mkv_path.name} (dur={info.duration:.1f}s) ==="]
    bucket = -1
    buf = []
    for s in segs:
        b = int(s["start"] // 60)
        if b != bucket:
            if buf:
                lines.append(f"[{bucket:02d}:00] " + " ".join(buf))
            bucket = b
            buf = [s["text"]]
        else:
            buf.append(s["text"])
    if buf:
        lines.append(f"[{bucket:02d}:00] " + " ".join(buf))
    summary_path = out_dir / f"{mkv_path.stem}_summary.txt"
    summary_path.write_text("\n".join(lines))
    return str(summary_path)


def main():
    raw_dir = Path(sys.argv[1])
    wav_dir = Path(sys.argv[2])
    out_dir = Path(sys.argv[3])
    model_size = sys.argv[4] if len(sys.argv) > 4 else "base"
    wav_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    mkvs = sorted(raw_dir.glob("*.mkv"))
    cpus = os.cpu_count() or 4
    workers = min(len(mkvs), max(1, cpus // 2))
    threads_per = max(1, cpus // workers)
    print(f"Transcribing {len(mkvs)} files with model={model_size}, workers={workers}, threads/worker={threads_per}")

    tasks = [(m, wav_dir, out_dir, model_size, threads_per) for m in mkvs]
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(transcribe_one, tasks):
            print("Done:", res)


if __name__ == "__main__":
    main()
