#!/usr/bin/env python3
"""Recording watcher (Watchdog real-time + 3 sweeps/hour within Mon-Sat 17:00-00:00 ART).

Safety guarantees:
- Never modifies or deletes original recordings
- Ignores temporary/incomplete files and actively written OBS files
- Verifies file size/mtime stability and valid ffprobe duration before registering
- Uses SHA-256 fingerprint in StateDB to guarantee zero duplicates
"""
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from agent.state_db import StateDB, compute_fingerprint


def is_in_schedule_window(cfg: dict, now: Optional[datetime] = None) -> bool:
    tz = ZoneInfo(cfg["timezone"])
    dt = now or datetime.now(tz)
    weekday = dt.weekday()  # 0=Mon .. 6=Sun
    ch = cfg["schedule"]["channels_by_weekday"].get(weekday)
    if ch is None:
        return False
    h_start = int(cfg["schedule"]["window_start_hour"])
    h_end = int(cfg["schedule"]["window_end_hour"])
    return h_start <= dt.hour < h_end


def calendar_channel_for_dt(cfg: dict, dt: Optional[datetime] = None) -> Optional[str]:
    tz = ZoneInfo(cfg["timezone"])
    d = dt or datetime.now(tz)
    return cfg["schedule"]["channels_by_weekday"].get(d.weekday())


def is_ignored_file(path: Path, cfg: dict) -> bool:
    name = path.name.lower()
    wcfg = cfg["watcher"]
    if any(name.startswith(p.lower()) for p in wcfg["ignore_prefixes"]):
        return True
    if any(name.endswith(s.lower()) for s in wcfg["ignore_suffixes"]):
        return True
    return path.suffix.lower() not in [e.lower() for e in wcfg["video_extensions"]]


def probe_video_duration(path: Path) -> Optional[float]:
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=20,
        )
        if res.returncode != 0:
            return None
        val = float(res.stdout.strip())
        return val if val > 0 else None
    except Exception:
        return None


def is_file_unlocked_and_stable(
    path: Path,
    checks: int = 3,
    interval_sec: float = 10.0,
) -> bool:
    """Confirm OBS has closed the file: size & mtime unchanged across checks, readable."""
    if not path.exists() or not path.is_file():
        return False
    prev_size = -1
    prev_mtime = -1.0
    for i in range(max(1, checks)):
        try:
            st = path.stat()
        except OSError:
            return False
        if st.st_size <= 0:
            return False
        # On Windows, opening in 'rb+' without writing fails with PermissionError if OBS holds write lock
        if os.name == "nt":
            try:
                with open(path, "rb+"):
                    pass
            except OSError:
                return False
        if i > 0 and (st.st_size != prev_size or st.st_mtime != prev_mtime):
            return False
        prev_size, prev_mtime = st.st_size, st.st_mtime
        if i < checks - 1 and interval_sec > 0:
            time.sleep(interval_sec)
    return True


class StreamWatcher:
    def __init__(self, watch_dir: Path, cfg: dict, db: StateDB, on_new_recording: Optional[Callable[[int], None]] = None):
        self.watch_dir = Path(watch_dir)
        self.cfg = cfg
        self.db = db
        self.on_new_recording = on_new_recording
        self._observer: Optional[Observer] = None

    def scan_once(self, check_stability: bool = True) -> List[int]:
        """Scan watch_dir recursively and register any new, completed video recordings."""
        registered: List[int] = []
        if not self.watch_dir.exists():
            return registered

        wcfg = self.cfg["watcher"]
        min_dur = float(wcfg.get("min_duration_sec", 60))
        checks = int(wcfg.get("stability_checks", 3)) if check_stability else 1
        interval = float(wcfg.get("stability_interval_sec", 10)) if check_stability else 0.0

        for path in sorted(self.watch_dir.rglob("*")):
            if not path.is_file() or is_ignored_file(path, self.cfg):
                continue
            # Quick skip if exact path already tracked and completed/in-progress
            if self.db.get_by_path(str(path.resolve())):
                continue
            if not is_file_unlocked_and_stable(path, checks=checks, interval_sec=interval):
                continue
            dur = probe_video_duration(path)
            if dur is None or dur < min_dur:
                continue
            fp = compute_fingerprint(path)
            if self.db.get_by_fingerprint(fp):
                continue
            mtime_dt = datetime.fromtimestamp(path.stat().st_mtime, tz=ZoneInfo(self.cfg["timezone"]))
            cal_ch = calendar_channel_for_dt(self.cfg, mtime_dt)
            rec_id = self.db.register_recording(path, dur, cal_ch, fingerprint=fp)
            if rec_id is not None:
                registered.append(rec_id)
                if self.on_new_recording:
                    self.on_new_recording(rec_id)
        return registered

    def start_realtime(self, callback: Callable[[Path], None]):
        class _Handler(FileSystemEventHandler):
            def __init__(self, cfg, cb):
                self.cfg = cfg
                self.cb = cb

            def on_created(self, event):
                if not event.is_directory:
                    p = Path(event.src_path)
                    if not is_ignored_file(p, self.cfg):
                        self.cb(p)

            def on_moved(self, event):
                if not event.is_directory:
                    p = Path(event.dest_path)
                    if not is_ignored_file(p, self.cfg):
                        self.cb(p)

        self._observer = Observer()
        self._observer.schedule(_Handler(self.cfg, callback), str(self.watch_dir), recursive=True)
        self._observer.start()

    def stop_realtime(self):
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
