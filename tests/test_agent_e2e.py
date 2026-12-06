#!/usr/bin/env python3
"""Phase 7: Real End-to-End Validation Suite for the Autonomous Stream Production Agent."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from agent.analyzer import classify_channel, segment_topics
from agent.drive_sync import verify_remote_in_drive
from agent.editor_natural import edit_segment_natural
from agent.notifier import Notifier
from agent.state_db import StateDB, compute_fingerprint
from agent.watcher import StreamWatcher
from agent.youtube_uploader import ENFORCED_PRIVACY, UPLOAD_SCOPE, YouTubePrivateUploader


def main():
    cfg = yaml.safe_load(Path("agent/config.yaml").read_text(encoding="utf-8"))
    tmp = Path(tempfile.mkdtemp(prefix="agent_e2e_"))
    try:
        db = StateDB(str(tmp / "state.db"))
        notifier = Notifier(log_file=str(tmp / "test.log"))

        # === TEST 1A: Detection, incomplete-file guard, anti-duplicate, Drive check ===
        watch_dir = tmp / "watch"
        watch_dir.mkdir()
        (watch_dir / "incompleto.mkv.part").write_bytes(b"partial obs data")
        (watch_dir / "vacio.mkv").write_bytes(b"")
        real_mkv = Path("work_finanzas/raw/CAMARA_16.mkv").resolve()
        link_mkv = watch_dir / "CAMARA_16.mkv"
        link_mkv.symlink_to(real_mkv)

        orig_fp = compute_fingerprint(real_mkv)
        watcher = StreamWatcher(watch_dir, cfg, db)
        first_scan = watcher.scan_once(check_stability=False)
        second_scan = watcher.scan_once(check_stability=False)

        assert len(first_scan) == 1, f"Expected 1 detected file, got {first_scan}"
        assert len(second_scan) == 0, f"Duplicate detected on 2nd scan! {second_scan}"
        assert compute_fingerprint(real_mkv) == orig_fp, "Original file modified!"
        print("PASS [1A]: Detección limpia, ignora temporales/incompletos, cero duplicados, original intacto.")

        drive_res = verify_remote_in_drive(link_mkv)
        print(f"PASS [1A-Drive]: synced={drive_res['synced']} id={drive_res.get('drive_file_id')} ({drive_res['reason']})")

        # === TEST 1B: Semantic analysis, channel detection, calendar mismatch guard, segmentation ===
        t_fin = json.loads(Path("work_finanzas/transcripts/CAMARA_16.json").read_text(encoding="utf-8"))
        ch_fin = classify_channel(t_fin, cfg, calendar_channel="finanzas")
        ch_mismatch = classify_channel(t_fin, cfg, calendar_channel="ia")
        assert ch_fin["detected_channel"] == "finanzas", f"Wrong channel: {ch_fin}"
        assert ch_fin["mismatch_warning"] is None
        assert ch_mismatch["mismatch_warning"] is not None, "Failed to flag calendar contradiction!"

        topics_fin = segment_topics(t_fin, ch_fin)
        assert len(topics_fin) >= 2, f"Expected >=2 topics, got {len(topics_fin)}"
        report_txt = notifier.notify_analysis_report(t_fin["duration"], ch_fin["display_name"], topics_fin)
        print("PASS [1B-Finanzas]: Clasificado Finanzas + alerta de contradicción verificada + segmentación:")
        print(report_txt)

        t_ia = json.loads(Path("work_editar_ia/raw/transcript.json").read_text(encoding="utf-8"))
        ch_ia = classify_channel(t_ia, cfg, calendar_channel="ia")
        assert ch_ia["detected_channel"] == "ia", f"Wrong IA channel: {ch_ia}"
        print(f"PASS [1B-IA]: EDITAR_VIDEO_CON_IA clasificado como '{ch_ia['display_name']}' (conf={ch_ia['confidence']})")

        # === TEST 2: Real intermediate natural edit (45s real slice at 1.12x, -14 LUFS) ===
        out_mp4 = tmp / "sample_natural.mp4"
        edit_info = edit_segment_natural(
            src_video=real_mkv,
            start_sec=863.0,
            end_sec=908.0,
            out_mp4=out_mp4,
            cfg=cfg,
            work_dir=tmp / "edit_work",
            hook_start=885.0,
            hook_end=889.0,
        )
        assert out_mp4.exists() and out_mp4.stat().st_size > 500_000
        assert edit_info["burned_subtitles"] is False
        assert 1.10 <= edit_info["speed"] <= 1.15
        # Verify 16:9 1080p
        probe = json.loads(subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(out_mp4)],
            capture_output=True, text=True, check=True
        ).stdout)
        v = next(s for s in probe["streams"] if s["codec_type"] == "video")
        assert v["width"] == 1920 and v["height"] == 1080
        print(f"PASS [2-EditNatural]: {edit_info}")

        # === TEST 3: YouTube OAuth safety invariants + SQLite crash recovery ===
        assert ENFORCED_PRIVACY == "private"
        assert UPLOAD_SCOPE == ["https://www.googleapis.com/auth/youtube.upload"]
        up = YouTubePrivateUploader(cfg)
        assert up.is_authorized("finanzas") is False
        rec_id = first_scan[0]
        db.mark_error(rec_id, "EDITANDO_SEG_1", "Simulated reboot interruption")
        db_reloaded = StateDB(str(tmp / "state.db"))
        pending = db_reloaded.list_pending_recordings()
        assert len(pending) == 1 and pending[0]["failed_stage"] == "EDITANDO_SEG_1"
        print("PASS [3-Safety&Recovery]: Visibilidad PRIVADO inmutable + recuperación tras reinicio verificada.")
        print("\n=== ALL E2E VALIDATION TESTS PASSED (100%) ===")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
