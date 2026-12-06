#!/usr/bin/env python3
"""Audio mastering (-14 LUFS) and podcast-style voice-note generator."""
import subprocess
import sys
from pathlib import Path


VOICE_FILTER_CHAIN = (
    "highpass=f=80,"
    "equalizer=f=180:t=q:w=1.2:g=2.2,"
    "equalizer=f=320:t=q:w=1.5:g=-1.8,"
    "equalizer=f=3200:t=q:w=1.4:g=2.5,"
    "equalizer=f=8500:t=q:w=1.2:g=1.5,"
    "acompressor=threshold=-18dB:ratio=3:attack=8:release=90:makeup=2,"
    "loudnorm=I=-14:TP=-1.5:LRA=7"
)


def master_audio(input_path: str, output_path: str, speed: float = 1.0):
    """Master voice audio to broadcast -14 LUFS with EQ + compression."""
    af = VOICE_FILTER_CHAIN
    if abs(speed - 1.0) > 1e-3:
        af = f"atempo={speed:.3f}," + af
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-af", af,
        "-ar", "48000", "-ac", "2",
        output_path,
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return output_path


def generate_voice_note(text: str, output_mp3: str):
    """Generate a mastered podcast-style voice note using es-AR-TomasNeural."""
    out = Path(output_mp3)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw_mp3 = str(out.with_suffix(".raw.mp3"))
    subprocess.run([
        "edge-tts",
        "--voice", "es-AR-TomasNeural",
        "--pitch=-5Hz",
        "--rate=+6%",
        "--text", text,
        "--write-media", raw_mp3,
    ], check=True)
    subprocess.run([
        "ffmpeg", "-y", "-i", raw_mp3,
        "-af", VOICE_FILTER_CHAIN,
        "-c:a", "libmp3lame", "-b:a", "192k",
        str(out),
    ], check=True, capture_output=True)
    Path(raw_mp3).unlink(missing_ok=True)
    return str(out)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "voicenote":
        generate_voice_note(sys.argv[2], sys.argv[3])
        print("Voice note created:", sys.argv[3])
    elif len(sys.argv) >= 4 and sys.argv[1] == "master":
        spd = float(sys.argv[4]) if len(sys.argv) >= 5 else 1.0
        master_audio(sys.argv[2], sys.argv[3], speed=spd)
        print("Mastered:", sys.argv[3])
    else:
        print("Usage: audio_master.py voicenote <text> <out.mp3> | master <in> <out> [speed]")
