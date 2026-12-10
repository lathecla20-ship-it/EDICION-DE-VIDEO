#!/usr/bin/env python3
"""Phase 6: Autonomous Stream Production Orchestrator.

Runs persistently in background (Windows Task Scheduler or daemon mode):
- Real-time Watchdog + 3 sweeps/hour during Mon-Sat 17:00-00:00 ART
- Never interrupts active jobs after 00:00
- Recovers unfinished jobs cleanly from SQLite after reboot without duplicating completed steps
- Supports phased execution flags (--detect-only, --analyze-only, --no-upload, --once)
"""
import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Optional

import yaml

from agent.analyzer import classify_channel, segment_topics, transcribe_video
from agent.drive_sync import verify_remote_in_drive
from agent.editor_natural import edit_segment_natural
from agent.notifier import Notifier
from agent.state_db import StateDB
from agent.watcher import StreamWatcher, is_in_schedule_window
from agent.youtube_uploader import YouTubePrivateUploader


class StreamOrchestrator:
    def __init__(
        self,
        cfg_path: str = "agent/config.yaml",
        watch_dir_override: Optional[str] = None,
        work_root: str = "agent_work",
        enable_upload: bool = True,
        analyze_only: bool = False,
        detect_only: bool = False,
    ):
        self.cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
        self.db = StateDB(self.cfg["database"]["path"])
        self.notifier = Notifier(
            log_file=self.cfg["notifications"]["log_file"],
            token_env=self.cfg["notifications"]["telegram_token_env"],
            chat_env=self.cfg["notifications"]["telegram_chat_id_env"],
        )
        default_dir = self.cfg["watcher"]["watch_dir_windows"] if os.name == "nt" else "work_finanzas/raw"
        self.watch_dir = Path(watch_dir_override or os.environ.get("STREAM_WATCH_DIR", default_dir))
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.enable_upload = enable_upload
        self.analyze_only = analyze_only
        self.detect_only = detect_only
        self.uploader = YouTubePrivateUploader(self.cfg)
        self._stop = False

    def process_recording(self, rec: dict, existing_transcript: Optional[Path] = None):
        rec_id = rec["id"]
        file_path = Path(rec["file_path"])
        rec_work = self.work_root / f"rec_{rec_id:04d}_{file_path.stem}"
        rec_work.mkdir(parents=True, exist_ok=True)

        if self.detect_only:
            self.notifier.notify_detected(rec["file_name"], rec["duration_sec"])
            return

        # 1. Verify Drive sync without re-uploading
        if not rec.get("drive_synced"):
            self.db.update_recording(rec_id, state="SINCRONIZANDO")
            sync = verify_remote_in_drive(file_path)
            self.db.update_recording(
                rec_id,
                state="SINCRONIZADA",
                drive_synced=1 if sync.get("synced") else 0,
                drive_file_id=sync.get("drive_file_id"),
            )
            self.db.log_event("INFO", f"Drive check: {sync.get('reason')}", rec_id, "SINCRONIZADA")

        # 2. Transcribe locally (never repeat if already done)
        transcript_path = Path(rec["transcript_path"]) if rec.get("transcript_path") else (rec_work / "transcript.json")
        if existing_transcript and existing_transcript.exists():
            transcript_path = existing_transcript

        if not transcript_path.exists():
            self.db.update_recording(rec_id, state="TRANSCRIBIENDO")
            self.notifier.notify_detected(rec["file_name"], rec["duration_sec"])
            try:
                transcript = transcribe_video(file_path, transcript_path, self.cfg)
                self.db.update_recording(rec_id, transcript_path=str(transcript_path))
            except Exception as e:
                self.db.mark_error(rec_id, "TRANSCRIBIENDO", str(e))
                self.notifier.notify_error(rec["file_name"], "TRANSCRIBIENDO", str(e))
                return
        else:
            transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
            self.db.update_recording(rec_id, transcript_path=str(transcript_path))

        # 3. Analyze & Segment (never repeat if analysis already stored)
        if not rec.get("analysis_json"):
            self.db.update_recording(rec_id, state="ANALIZANDO")
            ch_info = classify_channel(transcript, self.cfg, rec.get("calendar_channel"))
            topics = segment_topics(transcript, ch_info)
            analysis = {"channel": ch_info, "topics": topics}
            self.db.update_recording(
                rec_id,
                detected_channel=ch_info["detected_channel"],
                analysis_json=json.dumps(analysis, ensure_ascii=False),
            )
            for t in topics:
                self.db.upsert_segment(
                    rec_id,
                    t["segment_index"],
                    topic_name=t["topic_name"],
                    start_sec=t["start_sec"],
                    end_sec=t["end_sec"],
                    hook_start_sec=t.get("hook_start_sec"),
                    hook_end_sec=t.get("hook_end_sec"),
                    title=t["seo"]["title"],
                    description=t["seo"]["description"],
                    tags_json=json.dumps(t["seo"]["tags"], ensure_ascii=False),
                    channel_key=ch_info["detected_channel"],
                    state="PENDIENTE",
                )

            self.notifier.notify_analysis_report(
                duration_sec=rec["duration_sec"],
                channel_name=ch_info["display_name"],
                topics=topics,
                mismatch_warning=ch_info.get("mismatch_warning"),
            )

            # Calendar contradiction guard: NEVER guess
            if ch_info.get("mismatch_warning") and not rec.get("channel_confirmed"):
                self.db.update_recording(rec_id, state="ESPERANDO_CONFIRMACION")
                return
        else:
            analysis = json.loads(rec["analysis_json"])
            ch_info = analysis["channel"]

        if self.analyze_only:
            self.db.update_recording(rec_id, state="SEGMENTANDO")
            return

        # 4. Edit each independent segment (skip already edited segments on recovery)
        self.db.update_recording(rec_id, state="EDITANDO")
        segments = self.db.get_segments(rec_id)
        channel_key = rec.get("detected_channel") or ch_info["detected_channel"]

        for seg in segments:
            if seg.get("edited_path") and Path(seg["edited_path"]).exists() and seg["state"] in ("EDITADO", "SUBIDO", "VERIFICADO"):
                continue
            seg_work = rec_work / f"seg_{seg['segment_index']:02d}"
            out_mp4 = rec_work / "edited" / f"{file_path.stem}_V{seg['segment_index']:02d}_{channel_key}.mp4"
            try:
                edit_info = edit_segment_natural(
                    src_video=file_path,
                    start_sec=seg["start_sec"],
                    end_sec=seg["end_sec"],
                    out_mp4=out_mp4,
                    cfg=self.cfg,
                    work_dir=seg_work,
                    hook_start=seg.get("hook_start_sec"),
                    hook_end=seg.get("hook_end_sec"),
                )
                self.db.upsert_segment(
                    rec_id,
                    seg["segment_index"],
                    edited_path=str(out_mp4),
                    final_duration_sec=edit_info["final_duration_sec"],
                    edit_log_json=json.dumps(edit_info, ensure_ascii=False),
                    state="EDITADO",
                )
            except Exception as e:
                self.db.mark_error(rec_id, f"EDITANDO_SEG_{seg['segment_index']}", str(e))
                self.notifier.notify_error(rec["file_name"], f"EDITANDO_SEG_{seg['segment_index']}", str(e))
                return

        # 5. Upload to YouTube strictly PRIVATE (if enabled & authorized)
        segments = self.db.get_segments(rec_id)
        if self.enable_upload:
            if not self.uploader.is_authorized(channel_key):
                self.db.log_event(
                    "WARNING",
                    f"Canal '{channel_key}' sin autorización OAuth todavía; videos guardados localmente sin subir.",
                    rec_id,
                    "SUBIENDO_YOUTUBE",
                )
            else:
                self.db.update_recording(rec_id, state="SUBIENDO_YOUTUBE")
                for seg in segments:
                    if seg.get("youtube_video_id") and seg.get("privacy_verified") == "private":
                        continue
                    try:
                        res = self.uploader.upload_private(
                            video_path=Path(seg["edited_path"]),
                            channel_key=channel_key,
                            title=seg["title"],
                            description=seg["description"],
                            tags=json.loads(seg["tags_json"] or "[]"),
                        )
                        self.db.upsert_segment(
                            rec_id,
                            seg["segment_index"],
                            youtube_video_id=res["video_id"],
                            youtube_url=res["url"],
                            privacy_verified=res["privacy_verified"],
                            state="VERIFICADO",
                        )
                    except Exception as e:
                        self.db.mark_error(rec_id, f"SUBIENDO_SEG_{seg['segment_index']}", str(e))
                        self.notifier.notify_error(rec["file_name"], f"SUBIENDO_SEG_{seg['segment_index']}", str(e))
                        return

        self.db.update_recording(rec_id, state="COMPLETADA")
        self.notifier.notify_completed(self.db.get_segments(rec_id))

    def run_once(self, check_stability: bool = False):
        watcher = StreamWatcher(self.watch_dir, self.cfg, self.db)
        watcher.scan_once(check_stability=check_stability)
        for rec in self.db.list_pending_recordings():
            self.process_recording(rec)

    def run_daemon(self):
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "_stop", True))
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "_stop", True))

        watcher = StreamWatcher(self.watch_dir, self.cfg, self.db)
        sweep_interval = max(300, int(3600 / max(1, int(self.cfg["schedule"]["sweeps_per_hour"]))))
        self.notifier.send(f"Agente autónomo iniciado. Vigilando: {self.watch_dir} (barrido cada {sweep_interval//60} min en franja 17:00-00:00 ART).")

        pending_realtime = set()
        if self.watch_dir.exists():
            watcher.start_realtime(lambda p: pending_realtime.add(p))

        last_sweep = 0.0
        try:
            while not self._stop:
                # 1. Always finish any in-progress / reboot-recovered jobs (even past 00:00!)
                for rec in self.db.list_pending_recordings():
                    if self._stop:
                        break
                    self.process_recording(rec)

                # 2. Only detect NEW recordings inside Mon-Sat 17:00-00:00 ART
                now_ts = time.time()
                if is_in_schedule_window(self.cfg) and (pending_realtime or (now_ts - last_sweep) >= sweep_interval):
                    pending_realtime.clear()
                    watcher.scan_once(check_stability=True)
                    last_sweep = now_ts

                time.sleep(15)
        finally:
            watcher.stop_realtime()


def main():
    ap = argparse.ArgumentParser(description="Agente Autónomo de Producción de Streams")
    ap.add_argument("--config", default="agent/config.yaml")
    ap.add_argument("--watch-dir", default=None)
    ap.add_argument("--once", action="store_true", help="Ejecutar un ciclo único y salir")
    ap.add_argument("--detect-only", action="store_true", help="Solo probar detección sin editar")
    ap.add_argument("--analyze-only", action="store_true", help="Solo detectar, transcribir y segmentar")
    ap.add_argument("--no-upload", action="store_true", help="Editar localmente sin subir a YouTube")
    ap.add_argument("--confirm-channel", nargs=2, metavar=("REC_ID", "CHANNEL"), help="Confirmar canal (finanzas|ia) tras discrepancia")
    args = ap.parse_args()

    orch = StreamOrchestrator(
        cfg_path=args.config,
        watch_dir_override=args.watch_dir,
        enable_upload=not args.no_upload,
        analyze_only=args.analyze_only,
        detect_only=args.detect_only,
    )
    if args.confirm_channel:
        from agent.owner_auth import OwnerAuthGate
        rec_id, ch = int(args.confirm_channel[0]), args.confirm_channel[1]
        OwnerAuthGate().require_interactive_2fa(f"Confirmar canal '{ch}' para grabación #{rec_id}")
        orch.db.update_recording(rec_id, detected_channel=ch, channel_confirmed=1, state="SEGMENTANDO")
        print(f"Canal confirmado: grabación #{rec_id} -> '{ch}'. Lista para continuar.")
        return
    if args.once:
        orch.run_once(check_stability=False)
    else:
        orch.run_daemon()


if __name__ == "__main__":
    main()
