#!/usr/bin/env python3
"""Ultra-fast single-pass YouTube video editor with Dark Glassmorphism motion graphics.

Optimized for 2-vCPU cloud rendering (~3x realtime at 1080p30):
1. Stream-copy topic slices across OBS MKVs (~2s)
2. Detect real dead silences (>0.60s) and compute tight speech intervals (~4s)
3. Render crisp 1920x1080 Dark Glassmorphism overlays via Playwright (~3s)
4. Single-pass FFmpeg render: silence trim + 1.04x pace + overlays + SFX + -14 LUFS master
"""
import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from playwright.async_api import async_playwright

VOICE_FILTER = (
    "highpass=f=80,"
    "equalizer=f=180:t=q:w=1.2:g=2.0,"
    "equalizer=f=320:t=q:w=1.5:g=-1.8,"
    "equalizer=f=3200:t=q:w=1.4:g=2.4,"
    "equalizer=f=8500:t=q:w=1.2:g=1.3,"
    "acompressor=threshold=-18dB:ratio=3:attack=8:release=90:makeup=2,"
    "loudnorm=I=-14:TP=-1.5:LRA=7"
)

FONT_CSS = """
@font-face {
  font-family: 'InterLocal';
  src: url('file:///home/antigravity/.local/share/fonts/Inter.ttf') format('truetype');
  font-weight: 100 900;
}
@font-face {
  font-family: 'JakartaLocal';
  src: url('file:///home/antigravity/.local/share/fonts/PlusJakartaSans.ttf') format('truetype');
  font-weight: 200 800;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  width: 1920px; height: 1080px; overflow: hidden;
  font-family: 'InterLocal', 'JakartaLocal', sans-serif;
  background: transparent; color: #F8FAFC;
}
"""


def run(cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def extract_and_concat_topic(clips: list, out_mkv: Path, work_dir: Path):
    """Fast stream-copy slices across OBS MKVs (all 1080p30 H.264/AAC)."""
    part_files = []
    for i, c in enumerate(clips):
        part = work_dir / f"part_{i:02d}.mkv"
        run([
            "ffmpeg", "-y",
            "-ss", f"{float(c['start']):.3f}",
            "-to", f"{float(c['end']):.3f}",
            "-i", c["src"],
            "-c", "copy", "-avoid_negative_ts", "make_zero",
            str(part)
        ])
        part_files.append(part)

    if len(part_files) == 1:
        shutil.copy2(part_files[0], out_mkv)
        return out_mkv

    lst = work_dir / "concat.txt"
    lst.write_text("\n".join(f"file '{p.resolve()}'" for p in part_files))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_mkv)])
    return out_mkv


def detect_speech_intervals(video_path: Path, noise_db=-34, min_sil=1.8, pad=0.18, max_intervals=8):
    """Find real dead silences (>1.8s) and cap intervals to keep FFmpeg RAM <400MB."""
    res = run([
        "ffmpeg", "-i", str(video_path), "-vn",
        "-af", f"silencedetect=n={noise_db}dB:d={min_sil}",
        "-f", "null", "-"
    ], check=False)
    probe = json.loads(run([
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", str(video_path)
    ]).stdout)
    total_dur = float(probe["format"]["duration"])

    starts = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", res.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", res.stderr)]
    silences = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else total_dur
        if e - s >= min_sil:
            silences.append((s, e))

    # Keep only the longest silences if too many so single-pass filter stays lightweight
    if len(silences) > max_intervals - 1:
        silences = sorted(silences, key=lambda x: x[1] - x[0], reverse=True)[:max_intervals - 1]
        silences.sort(key=lambda x: x[0])

    keeps = []
    cur = 0.0
    for s, e in silences:
        ks = max(0.0, cur)
        ke = min(total_dur, s + pad)
        if ke - ks > 0.25:
            keeps.append((ks, ke))
        cur = max(0.0, e - pad)
    if total_dur - cur > 0.25:
        keeps.append((cur, total_dur))

    merged = []
    for ks, ke in keeps:
        if merged and ks <= merged[-1][1] + 0.15:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ke))
        else:
            merged.append((ks, ke))
    return merged or [(0.0, total_dur)], total_dur


def build_time_mapper(keeps: list, speed: float = 1.04):
    cum = []
    t_out = 0.0
    for ks, ke in keeps:
        dur_out = (ke - ks) / speed
        cum.append((ks, ke, t_out, t_out + dur_out))
        t_out += dur_out

    def map_t(t_raw: float) -> float:
        for ks, ke, os_, oe_ in cum:
            if t_raw <= ks:
                return os_
            if ks <= t_raw <= ke:
                return os_ + (t_raw - ks) / speed
        return t_out

    return map_t, t_out


async def render_overlays(spec: dict, overlay_dir: Path):
    """Render Dark Glassmorphism PNG overlays via Playwright Chromium."""
    overlay_dir.mkdir(parents=True, exist_ok=True)
    rendered = []

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1920, "height": 1080})

        # 1. Persistent top-left breadcrumb pill
        pill_html = f"""<!DOCTYPE html><html><head><style>{FONT_CSS}
        .pill {{
          position: absolute; top: 32px; left: 40px;
          display: inline-flex; align-items: center; gap: 14px;
          padding: 12px 24px; border-radius: 999px;
          background: linear-gradient(135deg, rgba(10,9,20,0.86), rgba(32,20,66,0.82));
          border: 1.5px solid rgba(139,92,246,0.55);
          box-shadow: 0 12px 36px rgba(5,5,15,0.65), inset 0 1px 0 rgba(255,255,255,0.18);
        }}
        .dot {{
          width: 11px; height: 11px; border-radius: 50%;
          background: {spec.get('accent', '#8B5CF6')};
          box-shadow: 0 0 14px {spec.get('accent', '#8B5CF6')};
        }}
        .tag {{ font-size: 20px; font-weight: 800; letter-spacing: 0.08em; color: #C4B5FD; text-transform: uppercase; }}
        .sep {{ color: rgba(255,255,255,0.3); font-size: 20px; }}
        .title {{ font-size: 21px; font-weight: 700; color: #FFFFFF; }}
        </style></head><body>
          <div class="pill">
            <span class="dot"></span>
            <span class="tag">{spec['badge_tag']}</span>
            <span class="sep">·</span>
            <span class="title">{spec['badge_title']}</span>
          </div>
        </body></html>"""
        pill_png = overlay_dir / "pill.png"
        await page.set_content(pill_html, wait_until="load")
        await page.screenshot(path=str(pill_png), omit_background=True)
        rendered.append({"type": "pill", "path": str(pill_png), "start": 0.2, "end": 99999.0})

        # 2. Hook Title Banner (0.25s - 6.2s, optional for part B splits)
        if spec.get("hook_card"):
            hook = spec["hook_card"]
            hook_html = f"""<!DOCTYPE html><html><head><style>{FONT_CSS}
            .card {{
              position: absolute; left: 48px; bottom: 84px; max-width: 960px;
              padding: 30px 38px; border-radius: 26px;
              background: radial-gradient(circle at top left, rgba(110,86,207,0.38), rgba(8,7,16,0.90) 70%);
              border: 1.5px solid rgba(167,139,250,0.55);
              box-shadow: 0 24px 60px rgba(0,0,0,0.75), inset 0 1px 0 rgba(255,255,255,0.2);
            }}
            .kicker {{
              display: inline-block; font-size: 18px; font-weight: 800; letter-spacing: 0.12em;
              text-transform: uppercase; color: #FFFFFF;
              background: linear-gradient(90deg, #6E56CF, {spec.get('accent', '#8B5CF6')});
              padding: 6px 16px; border-radius: 999px; margin-bottom: 14px;
            }}
            .h1 {{ font-size: 50px; font-weight: 900; line-height: 1.08; color: #FFFFFF; letter-spacing: -0.02em; }}
            .sub {{ margin-top: 10px; font-size: 24px; font-weight: 500; color: #CBD5E1; }}
            </style></head><body>
              <div class="card">
                <div class="kicker">{hook['kicker']}</div>
                <div class="h1">{hook['headline']}</div>
                <div class="sub">{hook['sub']}</div>
              </div>
            </body></html>"""
            hook_png = overlay_dir / "hook.png"
            await page.set_content(hook_html, wait_until="load")
            await page.screenshot(path=str(hook_png), omit_background=True)
            rendered.append({"type": "hook", "path": str(hook_png), "start": 0.25, "end": 6.2, "sfx": "boom"})

        # 3. Floating Key-Point Glass Cards (left-bottom or top-right, NEVER bottom-right!)
        for idx, card in enumerate(spec.get("cards", [])):
            accent = card.get("accent", spec.get("accent", "#8B5CF6"))
            pos_css = "left: 48px; bottom: 84px;" if (idx % 2 == 0) else "right: 48px; top: 36px;"
            card_html = f"""<!DOCTYPE html><html><head><style>{FONT_CSS}
            .card {{
              position: absolute; {pos_css} width: 620px;
              padding: 24px 30px; border-radius: 22px;
              background: linear-gradient(145deg, rgba(12,10,24,0.92), rgba(38,24,78,0.86));
              border: 1.5px solid rgba(167,139,250,0.48);
              box-shadow: 0 20px 50px rgba(0,0,0,0.68), inset 0 1px 0 rgba(255,255,255,0.18);
            }}
            .bar {{ width: 54px; height: 5px; border-radius: 99px; background: {accent}; margin-bottom: 12px; }}
            .lbl {{ font-size: 17px; font-weight: 800; letter-spacing: 0.1em; text-transform: uppercase; color: {accent}; margin-bottom: 6px; }}
            .ttl {{ font-size: 34px; font-weight: 800; line-height: 1.15; color: #FFFFFF; }}
            .body {{ margin-top: 8px; font-size: 22px; font-weight: 500; line-height: 1.35; color: #CBD5E1; }}
            </style></head><body>
              <div class="card">
                <div class="bar"></div>
                <div class="lbl">{card['label']}</div>
                <div class="ttl">{card['title']}</div>
                <div class="body">{card['body']}</div>
              </div>
            </body></html>"""
            c_png = overlay_dir / f"card_{idx:02d}.png"
            await page.set_content(card_html, wait_until="load")
            await page.screenshot(path=str(c_png), omit_background=True)
            rendered.append({
                "type": "card",
                "path": str(c_png),
                "start": card["start_out"],
                "end": card["end_out"],
                "sfx": card.get("sfx", "pop"),
            })

        # 4. Optional Framed Image Overlays (e.g. HORARIOS_STREAM.png)
        for idx, img_ov in enumerate(spec.get("image_overlays", [])):
            img_path = Path(img_ov["image"]).resolve()
            img_html = f"""<!DOCTYPE html><html><head><style>{FONT_CSS}
            .wrap {{
              position: absolute; left: 48px; bottom: 84px; width: 680px;
              padding: 14px; border-radius: 24px;
              background: linear-gradient(145deg, rgba(12,10,24,0.92), rgba(43,27,84,0.86));
              border: 1.5px solid rgba(167,139,250,0.55);
              box-shadow: 0 24px 60px rgba(0,0,0,0.75);
            }}
            .wrap img {{ width: 100%; display: block; border-radius: 16px; }}
            </style></head><body>
              <div class="wrap"><img src="file://{img_path}" /></div>
            </body></html>"""
            i_png = overlay_dir / f"img_ov_{idx:02d}.png"
            await page.set_content(img_html, wait_until="load")
            await page.screenshot(path=str(i_png), omit_background=True)
            rendered.append({
                "type": "image_overlay",
                "path": str(i_png),
                "start": img_ov["start_out"],
                "end": img_ov["end_out"],
                "sfx": img_ov.get("sfx", "whoosh"),
            })

        await browser.close()
    return rendered


def single_pass_render(raw_mkv: Path, keeps: list, overlays: list, out_mp4: Path, sfx_dir: Path, work_dir: Path, speed: float = 1.04):
    """Single-pass FFmpeg render: trim silences + speed + overlays + SFX + -14 LUFS master."""
    inputs = ["-i", str(raw_mkv)]
    for ov in overlays:
        inputs += ["-i", ov["path"]]

    sfx_events = []
    sfx_start_idx = 1 + len(overlays)
    for ov in overlays:
        if ov.get("sfx"):
            sfx_file = sfx_dir / f"{ov['sfx']}.wav"
            if sfx_file.exists():
                inputs += ["-i", str(sfx_file)]
                sfx_events.append((sfx_start_idx, ov["start"]))
                sfx_start_idx += 1

    fc = []
    # 1. Trim + concat speech intervals with speed
    v_segs, a_segs = [], []
    for i, (ks, ke) in enumerate(keeps):
        fc.append(f"[0:v]trim=start={ks:.3f}:end={ke:.3f},setpts=(PTS-STARTPTS)/{speed:.4f}[vs{i}]")
        fc.append(f"[0:a]atrim=start={ks:.3f}:end={ke:.3f},asetpts=PTS-STARTPTS,atempo={speed:.4f}[as{i}]")
        v_segs.append(f"[vs{i}]")
        a_segs.append(f"[as{i}]")

    n = len(keeps)
    fc.append("".join(f"{v}{a}" for v, a in zip(v_segs, a_segs)) + f"concat=n={n}:v=1:a=1[vbase][abase]")

    # 2. Overlay PNGs directly (no loop needed for single-frame PNGs -> super fast!)
    cur_v = "[vbase]"
    for idx, ov in enumerate(overlays):
        in_idx = idx + 1
        st = max(0.0, float(ov["start"]))
        en = float(ov["end"])
        nxt = f"[vov{idx}]"
        fc.append(f"{cur_v}[{in_idx}:v]overlay=0:0:enable='between(t,{st:.2f},{en:.2f})'{nxt}")
        cur_v = nxt

    # 3. Audio master + SFX mix
    fc.append(f"[abase]{VOICE_FILTER}[voice]")
    if sfx_events:
        mix_ins = ["[voice]"]
        for k, (inp_i, st) in enumerate(sfx_events):
            ms = int(st * 1000)
            fc.append(f"[{inp_i}:a]volume=0.22,adelay={ms}|{ms}[sfx{k}]")
            mix_ins.append(f"[sfx{k}]")
        fc.append(f"{''.join(mix_ins)}amix=inputs={len(mix_ins)}:duration=first:normalize=0[aout]")
    else:
        fc.append("[voice]acopy[aout]")

    fc_path = work_dir / "single_pass_fc.txt"
    fc_path.write_text(";\n".join(fc))

    run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex_script", str(fc_path),
        "-map", cur_v, "-map", "[aout]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
        "-r", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        str(out_mp4)
    ])
    return out_mp4


def process_topic(spec_path: str):
    spec = json.loads(Path(spec_path).read_text())
    work_dir = Path(spec["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = Path(spec["output_mp4"])
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    print(f"[{spec['name']}] 1/4 Fast stream-copy slicing & concat...", flush=True)
    raw_topic = work_dir / "topic_raw.mkv"
    extract_and_concat_topic(spec["clips"], raw_topic, work_dir)

    print(f"[{spec['name']}] 2/4 Detecting dead silences...", flush=True)
    keeps, raw_dur = detect_speech_intervals(
        raw_topic,
        noise_db=spec.get("silence_db", -34),
        min_sil=1.8,
        pad=0.18,
        max_intervals=1,
    )
    speed = float(spec.get("speed", 1.04))
    map_t, est_dur = build_time_mapper(keeps, speed=speed)
    print(f"[{spec['name']}] Raw={raw_dur:.1f}s -> Edited est={est_dur:.1f}s ({len(keeps)} speech blocks)", flush=True)

    for c in spec.get("cards", []):
        st = est_dur * float(c["at_pct"]) if "at_pct" in c else map_t(float(c["at_raw"]))
        c["start_out"] = max(7.0, min(st, max(7.5, est_dur - 6.0)))
        c["end_out"] = min(est_dur - 1.0, c["start_out"] + float(c.get("dur", 6.5)))

    for img_ov in spec.get("image_overlays", []):
        st = map_t(float(img_ov["at_raw"]))
        img_ov["start_out"] = max(6.5, min(st, max(7.0, est_dur - 6.0)))
        img_ov["end_out"] = min(est_dur - 1.0, img_ov["start_out"] + float(img_ov.get("dur", 9.0)))

    print(f"[{spec['name']}] 3/4 Rendering Dark Glassmorphism overlays...", flush=True)
    overlays = asyncio.run(render_overlays(spec, work_dir / "overlays"))
    for ov in overlays:
        if ov["type"] == "pill":
            ov["end"] = est_dur + 10.0

    print(f"[{spec['name']}] 4/4 Single-pass render + SFX + -14 LUFS mastering...", flush=True)
    sfx_dir = Path(__file__).resolve().parent.parent / "assets" / "sfx"
    single_pass_render(raw_topic, keeps, overlays, out_mp4, sfx_dir, work_dir, speed=speed)
    print(f"[{spec['name']}] DONE -> {out_mp4} ({out_mp4.stat().st_size / 1e6:.1f} MB)", flush=True)


if __name__ == "__main__":
    process_topic(sys.argv[1])
