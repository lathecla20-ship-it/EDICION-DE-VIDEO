#!/usr/bin/env python3
"""Procedural SFX generator for clean YouTube motion-graphic punctuation."""
import os
from pathlib import Path
import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, filtfilt

SR = 48000


def _save(path: Path, sig: np.ndarray):
    sig = np.clip(sig, -0.95, 0.95)
    wavfile.write(str(path), SR, (sig * 32767).astype(np.int16))


def gen_whoosh(dur=0.28):
    t = np.linspace(0, dur, int(SR * dur), endpoint=False)
    noise = np.random.randn(len(t))
    b, a = butter(4, [250 / (SR / 2), 2400 / (SR / 2)], btype="band")
    filtered = filtfilt(b, a, noise)
    env = np.sin(np.pi * (t / dur)) ** 1.8
    sig = filtered * env
    sig /= (np.max(np.abs(sig)) + 1e-9)
    return sig * 0.45


def gen_pop(dur=0.09):
    t = np.linspace(0, dur, int(SR * dur), endpoint=False)
    freq = np.linspace(520, 180, len(t))
    phase = 2 * np.pi * np.cumsum(freq) / SR
    env = np.exp(-t * 45) * np.minimum(t * 200, 1.0)
    return np.sin(phase) * env * 0.5


def gen_boom(dur=0.55):
    t = np.linspace(0, dur, int(SR * dur), endpoint=False)
    freq = 95 * np.exp(-t * 3.5) + 38
    phase = 2 * np.pi * np.cumsum(freq) / SR
    env = np.exp(-t * 5.2) * np.minimum(t * 120, 1.0)
    return np.sin(phase) * env * 0.6


def gen_tick(dur=0.045):
    t = np.linspace(0, dur, int(SR * dur), endpoint=False)
    env = np.exp(-t * 110)
    sig = (np.sin(2 * np.pi * 1600 * t) + 0.5 * np.sin(2 * np.pi * 3200 * t)) * env
    return sig * 0.35


def gen_chime(dur=0.35):
    t = np.linspace(0, dur, int(SR * dur), endpoint=False)
    env = np.exp(-t * 9.0) * np.minimum(t * 180, 1.0)
    sig = (0.6 * np.sin(2 * np.pi * 880 * t) + 0.4 * np.sin(2 * np.pi * 1318.5 * t)) * env
    return sig * 0.38


def generate_all(out_dir: str = "assets/sfx"):
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    _save(p / "whoosh.wav", gen_whoosh())
    _save(p / "pop.wav", gen_pop())
    _save(p / "boom.wav", gen_boom())
    _save(p / "tick.wav", gen_tick())
    _save(p / "chime.wav", gen_chime())
    print(f"Generated SFX pack in {p.resolve()}")


if __name__ == "__main__":
    generate_all()
