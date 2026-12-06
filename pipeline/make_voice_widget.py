#!/usr/bin/env python3
"""Generate a 100% self-contained inline HTML audio widget (base64 data URI) for voice notes."""
import base64
import subprocess
import sys
from pathlib import Path

VOICE_FILTER = (
    "highpass=f=80,"
    "equalizer=f=180:t=q:w=1.2:g=2.2,"
    "equalizer=f=320:t=q:w=1.5:g=-1.8,"
    "equalizer=f=3200:t=q:w=1.4:g=2.5,"
    "equalizer=f=8500:t=q:w=1.2:g=1.5,"
    "acompressor=threshold=-18dB:ratio=3:attack=8:release=90:makeup=2,"
    "loudnorm=I=-14:TP=-1.5:LRA=7"
)


def make_widget(text: str, title: str, out_html: str):
    out_p = Path(out_html)
    raw_mp3 = out_p.with_suffix(".raw.mp3")
    fin_mp3 = out_p.with_suffix(".32k.mp3")
    subprocess.run([
        "edge-tts", "--voice", "es-AR-TomasNeural",
        "--pitch=-5Hz", "--rate=+6%",
        "--text", text, "--write-media", str(raw_mp3)
    ], check=True)
    subprocess.run([
        "ffmpeg", "-y", "-i", str(raw_mp3),
        "-af", VOICE_FILTER, "-ac", "1", "-ar", "24000", "-b:a", "48k",
        str(fin_mp3)
    ], check=True, capture_output=True)
    b64 = base64.b64encode(fin_mp3.read_bytes()).decode("ascii")
    raw_mp3.unlink(missing_ok=True)
    fin_mp3.unlink(missing_ok=True)

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div class="py-2 flex items-center gap-3 border-y border-[var(--card-border)] min-w-0">
    <button id="playBtn" aria-label="Reproducir nota de voz"
      class="shrink-0 w-9 h-9 rounded-full bg-[var(--primary)] text-[var(--primary-foreground)] flex items-center justify-center hover:opacity-90 transition cursor-pointer">
      <svg id="playIcon" class="w-4 h-4 ml-0.5" fill="currentColor" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>
      <svg id="pauseIcon" class="w-4 h-4 hidden" fill="currentColor" viewBox="0 0 24 24"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>
    </button>
    <div class="flex-1 min-w-0 space-y-1">
      <div class="flex items-center justify-between gap-2 text-xs">
        <span class="font-medium truncate">{title}</span>
        <span id="timeLabel" class="font-mono tabular-nums text-[var(--muted-foreground)] shrink-0">0:00</span>
      </div>
      <input id="seek" type="range" min="0" max="100" value="0" step="0.1"
        class="w-full h-1.5 accent-[var(--primary)] cursor-pointer" />
    </div>
    <button id="speedBtn"
      class="shrink-0 px-2 py-1 text-xs font-mono rounded border border-[var(--card-border)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer">
      1.0x
    </button>
    <audio id="audio" preload="auto" src="data:audio/mpeg;base64,{b64}"></audio>
  </div>
  <script>
    const audio = document.getElementById('audio');
    const playBtn = document.getElementById('playBtn');
    const playIcon = document.getElementById('playIcon');
    const pauseIcon = document.getElementById('pauseIcon');
    const seek = document.getElementById('seek');
    const timeLabel = document.getElementById('timeLabel');
    const speedBtn = document.getElementById('speedBtn');
    const speeds = [1.0, 1.25, 1.5, 2.0];
    let spIdx = 0;
    const fmt = (s) => isFinite(s) ? `${{Math.floor(s/60)}}:${{Math.floor(s%60).toString().padStart(2,'0')}}` : '0:00';
    playBtn.onclick = () => audio.paused ? audio.play() : audio.pause();
    audio.onplay = () => {{ playIcon.classList.add('hidden'); pauseIcon.classList.remove('hidden'); }};
    audio.onpause = () => {{ playIcon.classList.remove('hidden'); pauseIcon.classList.add('hidden'); }};
    audio.onloadedmetadata = () => {{ timeLabel.textContent = `0:00 / ${{fmt(audio.duration)}}`; }};
    audio.ontimeupdate = () => {{
      if (audio.duration) {{
        seek.value = (audio.currentTime / audio.duration) * 100;
        timeLabel.textContent = `${{fmt(audio.currentTime)}} / ${{fmt(audio.duration)}}`;
      }}
    }};
    seek.oninput = () => {{ if (audio.duration) audio.currentTime = (seek.value / 100) * audio.duration; }};
    speedBtn.onclick = () => {{
      spIdx = (spIdx + 1) % speeds.length;
      audio.playbackRate = speeds[spIdx];
      speedBtn.textContent = speeds[spIdx] + 'x';
    }};
  </script>
</body>
</html>"""
    out_p.write_text(html)
    print(f"Wrote self-contained widget {out_p} ({out_p.stat().st_size//1024} KB)")


if __name__ == "__main__":
    make_widget(sys.argv[1], sys.argv[2], sys.argv[3])
