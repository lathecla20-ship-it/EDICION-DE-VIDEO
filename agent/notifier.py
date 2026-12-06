#!/usr/bin/env python3
"""Structured logging + Telegram/console notifications ('JEFE, ...')."""
import logging
import os
import urllib.parse
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, List, Optional


def format_duration_es(seconds: float) -> str:
    total = int(round(max(0.0, seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h} hora{'s' if h != 1 else ''} y {m} minuto{'s' if m != 1 else ''}"
    if m > 0:
        return f"{m} minuto{'s' if m != 1 else ''} y {s} segundo{'s' if s != 1 else ''}"
    return f"{s} segundos"


class Notifier:
    def __init__(self, log_file: str = "logs/agent.log", token_env: str = "TELEGRAM_BOT_TOKEN", chat_env: str = "TELEGRAM_CHAT_ID"):
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        self.logger = logging.getLogger("stream_agent")
        self.logger.setLevel(logging.INFO)
        if not self.logger.handlers:
            fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            fh = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
            fh.setFormatter(fmt)
            sh = logging.StreamHandler()
            sh.setFormatter(fmt)
            self.logger.addHandler(fh)
            self.logger.addHandler(sh)
        self.token_env = token_env
        self.chat_env = chat_env

    def send(self, text: str, level: str = "INFO") -> bool:
        getattr(self.logger, level.lower(), self.logger.info)(text.replace("\n", " | "))
        token = os.environ.get(self.token_env, "").strip()
        chat_id = os.environ.get(self.chat_env, "").strip()
        if not token or not chat_id:
            return False
        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode("utf-8")
            req = urllib.request.Request(url, data=data, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status == 200
        except Exception as e:
            self.logger.warning(f"No se pudo enviar notificación Telegram: {e}")
            return False

    def notify_detected(self, filename: str, duration_sec: float):
        msg = (
            "JEFE, DETECTÉ UNA NUEVA GRABACIÓN.\n"
            f"Archivo: {filename}\n"
            f"Duración: {format_duration_es(duration_sec)}.\n"
            "Comenzando análisis y transcripción."
        )
        self.send(msg)
        return msg

    def notify_analysis_report(
        self,
        duration_sec: float,
        channel_name: str,
        topics: List[Dict],
        mismatch_warning: Optional[str] = None,
    ):
        lines = [
            "JEFE, TERMINÉ EL ANÁLISIS DE LA TRANSMISIÓN.",
            f"Duración original: {format_duration_es(duration_sec)}.",
            f"Canal identificado: {channel_name}.",
        ]
        if mismatch_warning:
            lines.append(f"ATENCIÓN (CONTRADICCIÓN CALENDARIO): {mismatch_warning}")
            lines.append("Se pausó la edición hasta tu confirmación.")
        lines.append("\nTemas detectados:")
        for i, t in enumerate(topics, 1):
            lines.append(f"{i}. {t['topic_name']}")
        lines.append("\nSegmentos recomendados para producir:")
        for i, t in enumerate(topics, 1):
            st_m, st_s = divmod(int(t["start_sec"]), 60)
            en_m, en_s = divmod(int(t["end_sec"]), 60)
            lines.append(f"Video {i}: {t['topic_name']} ({st_m:02d}:{st_s:02d} -> {en_m:02d}:{en_s:02d})")
        if not mismatch_warning:
            lines.append("\nComenzando segmentación y edición.")
        msg = "\n".join(lines)
        self.send(msg)
        return msg

    def notify_completed(self, segments: List[Dict]):
        uploaded = [s for s in segments if s.get("youtube_url")]
        lines = [
            "JEFE, PROCESAMIENTO COMPLETADO.",
            f"Videos generados: {len(segments)}.",
            f"Videos subidos a YouTube: {len(uploaded)}.",
            "Todos están en PRIVADO.",
        ]
        for s in segments:
            url = s.get("youtube_url") or f"(Local: {s.get('edited_path', 'N/A')})"
            lines.append(f"- Video {s['segment_index']}: {s.get('title') or s['topic_name']} -> {url}")
        msg = "\n".join(lines)
        self.send(msg)
        return msg

    def notify_error(self, filename: str, stage: str, error_msg: str):
        msg = (
            "JEFE, HUBO UN ERROR EN EL PROCESAMIENTO.\n"
            f"Archivo: {filename}\n"
            f"Etapa: {stage}\n"
            f"Detalle: {error_msg}\n"
            "Los archivos originales están intactos."
        )
        self.send(msg, level="ERROR")
        return msg
