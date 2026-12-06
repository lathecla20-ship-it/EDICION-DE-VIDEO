#!/usr/bin/env python3
"""Phase 4: Clean, natural intermediate video editor for spontaneous livestreams.

Design rules:
- Preserves natural speaking style (no aggressive jump-cut choppiness)
- Speed: 1.10x - 1.15x (default 1.12x) preserving natural pitch
- Voice mastering: gentle denoise + EQ + moderate compression + -14 LUFS / -1.5 dBTP
- Optional background music with automatic sidechain ducking under voice
- Mild natural exposure/color polish, 16:9 horizontal, NO burned subtitles, NO heavy motion graphics
- Optional natural opening hook clip from inside the segment + smooth natural ending fade
"""
import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple


VOICE_CHAIN = (
    "highpass=f=80,"
    "afftdn=nf=-25,"
    "equalizer=f=180:t=q:w=1.2:g=1.8,"
    "equalizer=f=320:t=q:w=1.5:g=-1.5,"
    "equalizer=f=3200:t=q:w=1.4:g=2.2,"
    "equalizer=f=8500:t=q:w=1.2:g=1.0,"
    "acompressor=threshold=-18dB:ratio=2.8:attack=10:release=110:makeup=2,"
    "loudnorm=I=-14:TP=-1.5:LRA=7"
)


def _run(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def detect_long_pauses(video_path: Path, noise_db: int = -34, min_silence: float = 1.10, pad: float = 0.18, max_cuts: int = 20) -> Tuple[List[Tuple[float, float]], float]:
    """Detect only genuinely long pauses (>1.10s) to preserve natural cadence and breathing."""
    res = _run([
        "ffmpeg", "-i", str(video_path), "-vn",
        "-af", f"silencedetect=n={noise_db}dB:d={min_silence}",
        "-f", "null", "-"
    ], check=False)
    probe = json.loads(_run([
        "ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(video_path)
    ]).stdout)
    dur = float(probe["format"]["duration"])

    starts = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", res.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", res.stderr)]
    silences = [(s, ends[i] if i < len(ends) else dur) for i, s in enumerate(starts)]
    silences = [(s, e) for s, e in silences if (e - s) >= min_silence]

    if len(silences) > max_cuts:
        silences = sorted(silences, key=lambda x: x[1] - x[0], reverse=True)[:max_cuts]
        silences.sort(key=lambda x: x[0])

    keeps = []
    cur = 0.0
    for s, e in silences:
        ks, ke = max(0.0, cur), min(dur, s + pad)
        if ke - ks > 0.35:
            keeps.append((ks, ke))
        cur = max(0.0, e - pad)
    if dur - cur > 0.35:
        keeps.append((cur, dur))

    return keeps or [(0.0, dur)], dur


def edit_segment_natural(
    src_video: Path,
    start_sec: float,
    end_sec: float,
    out_mp4: Path,
    cfg: dict,
    work_dir: Path,
    hook_start: Optional[float] = None,
    hook_end: Optional[float] = None,
    music_path: Optional[Path] = None,
) -> Dict:
    """Produce one clean, natural, 16:9 edited video from a recording segment."""
    ecfg = cfg["editing_natural"]
    speed = float(ecfg.get("speed", 1.12))
    speed = max(float(ecfg.get("speed_min", 1.08)), min(float(ecfg.get("speed_max", 1.15)), speed))
    contrast = float(ecfg.get("color_eq_contrast", 1.03))
    saturation = float(ecfg.get("color_eq_saturation", 1.04))

    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    # 1. Fast stream-copy slice of the raw segment (original file is NEVER touched)
    raw_slice = work_dir / "raw_slice.mkv"
    _run([
        "ffmpeg", "-y",
        "-ss", f"{start_sec:.3f}", "-to", f"{end_sec:.3f}",
        "-i", str(src_video),
        "-c", "copy", "-avoid_negative_ts", "make_zero",
        str(raw_slice),
    ])

    # 2. Detect long pauses without destroying natural pauses/breaths
    keeps, raw_dur = detect_long_pauses(
        raw_slice,
        noise_db=int(ecfg.get("silence_noise_db", -34)),
        min_silence=float(ecfg.get("min_silence_sec", 1.10)),
        pad=float(ecfg.get("speech_pad_sec", 0.18)),
        max_cuts=6,  # Low RAM footprint + preserves natural cadence
    )

    # 3. Render main segment with natural color polish + speed + -14 LUFS voice master (+ optional sidechain music)
    main_mp4 = work_dir / "main_edited.mp4"
    fc = []
    v_labels, a_labels = [], []
    for i, (ks, ke) in enumerate(keeps):
        fc.append(f"[0:v]trim=start={ks:.3f}:end={ke:.3f},setpts=(PTS-STARTPTS)/{speed:.4f}[vs{i}]")
        fc.append(f"[0:a]atrim=start={ks:.3f}:end={ke:.3f},asetpts=PTS-STARTPTS,atempo={speed:.4f}[as{i}]")
        v_labels.append(f"[vs{i}]")
        a_labels.append(f"[as{i}]")

    n = len(keeps)
    fc.append("".join(f"{v}{a}" for v, a in zip(v_labels, a_labels)) + f"concat=n={n}:v=1:a=1[vcat][acat]")
    est_dur = sum((ke - ks) for ks, ke in keeps) / speed
    fade_out_st = max(0.5, est_dur - 0.45)

    # Subtle natural color/exposure polish + gentle end fade (NO subtitles, NO heavy graphics, NO constant zooms)
    fc.append(
        f"[vcat]eq=contrast={contrast:.3f}:saturation={saturation:.3f},"
        f"fade=t=in:st=0:d=0.25,fade=t=out:st={fade_out_st:.2f}:d=0.45,format=yuv420p[vout]"
    )

    inputs = ["-i", str(raw_slice)]
    if music_path and Path(music_path).exists():
        # Sidechain ducking: music drops automatically whenever Matías speaks
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        thr = float(ecfg.get("music_duck_threshold", 0.03))
        ratio = float(ecfg.get("music_duck_ratio", 6.0))
        fc.append(f"[acat]{VOICE_CHAIN},asplit=2[v_main][v_sc]")
        fc.append(f"[1:a]volume=0.14[mus_low]")
        fc.append(f"[mus_low][v_sc]sidechaincompress=threshold={thr}:ratio={ratio}:attack=25:release=350[mus_duck]")
        fc.append(f"[v_main][mus_duck]amix=inputs=2:duration=first:normalize=0,afade=t=out:st={fade_out_st:.2f}:d=0.45[aout]")
    else:
        fc.append(f"[acat]{VOICE_CHAIN},afade=t=out:st={fade_out_st:.2f}:d=0.45[aout]")

    fc_file = work_dir / "edit_fc.txt"
    fc_file.write_text(";\n".join(fc), encoding="utf-8")

    _run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex_script", str(fc_file),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
        "-r", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        str(main_mp4),
    ])

    # 4. Optional natural opening hook clip prepended cleanly (only if valid & inside segment)
    used_hook = False
    if hook_start is not None and hook_end is not None and (hook_end - hook_start) >= 2.0 and hook_start >= start_sec:
        hook_mp4 = work_dir / "hook_clip.mp4"
        h_dur = (hook_end - hook_start) / speed
        _run([
            "ffmpeg", "-y",
            "-ss", f"{hook_start:.3f}", "-to", f"{hook_end:.3f}",
            "-i", str(src_video),
            "-vf", f"setpts=PTS/{speed:.4f},eq=contrast={contrast:.3f}:saturation={saturation:.3f},fade=t=in:st=0:d=0.2,fade=t=out:st={max(0.2, h_dur-0.2):.2f}:d=0.2,format=yuv420p",
            "-af", f"atempo={speed:.4f},{VOICE_CHAIN}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-r", "30", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            str(hook_mp4),
        ])
        concat_txt = work_dir / "with_hook.txt"
        concat_txt.write_text(f"file '{hook_mp4.resolve()}'\nfile '{main_mp4.resolve()}'\n", encoding="utf-8")
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", "-movflags", "+faststart", str(out_mp4)])
        used_hook = True
    else:
        main_mp4.replace(out_mp4)

    final_probe = json.loads(_run([
        "ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(out_mp4)
    ]).stdout)
    final_dur = float(final_probe["format"]["duration"])

    return {
        "output_mp4": str(out_mp4),
        "raw_duration_sec": round(raw_dur, 2),
        "final_duration_sec": round(final_dur, 2),
        "speed": speed,
        "pauses_trimmed": max(0, len(keeps) - 1),
        "used_natural_hook": used_hook,
        "music_ducking": bool(music_path and Path(music_path).exists()),
        "burned_subtitles": False,
        "motion_graphics": "none/minimal",
        "target_lufs": -14.0,
    }
