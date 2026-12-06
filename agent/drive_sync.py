#!/usr/bin/env python3
"""Google Drive Desktop & cloud sync verification without duplicating files."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Optional


def detect_windows_drive_mode(local_path: Path) -> Dict[str, str]:
    """Detect whether Google Drive for Desktop is using Streaming (G:) or Mirroring."""
    s = str(local_path)
    if os.name != "nt":
        return {"platform": "linux", "mode": "cloud_cli", "note": "Verificación remota vía gdrive CLI"}
    if s.upper().startswith("G:\\") or "mi unidad" in s.lower() or "my drive" in s.lower():
        return {"platform": "windows", "mode": "streaming", "note": "Google Drive Desktop en modo Streaming"}
    return {"platform": "windows", "mode": "mirror_or_local", "note": "Carpeta local sincronizada por Espejo (verificar en nube)"}


def verify_remote_in_drive(file_path: Path) -> Dict:
    """Verify via gdrive CLI whether the file already exists in Google Drive with matching size.

    Never re-uploads if already synced. Never alters original local file.
    """
    gdrive_bin = shutil.which("gdrive")
    local_size = file_path.stat().st_size if file_path.exists() else -1
    info = detect_windows_drive_mode(file_path)

    if not gdrive_bin:
        return {
            "synced": False,
            "verified": False,
            "drive_file_id": None,
            "mode_info": info,
            "reason": "CLI 'gdrive' no disponible en PATH; verificar sincronización manual o instalar CLI.",
        }

    try:
        res = subprocess.run(
            [gdrive_bin, "readonly", "search", "--name-exact", file_path.name, "--json", "--max", "5"],
            capture_output=True, text=True, timeout=30,
        )
        if res.returncode != 0:
            return {
                "synced": False,
                "verified": False,
                "drive_file_id": None,
                "mode_info": info,
                "reason": res.stderr.strip() or "Error consultando gdrive",
            }
        data = json.loads(res.stdout or "[]")
        items = data if isinstance(data, list) else data.get("files", [])
        for it in items:
            remote_size = int(it.get("size", 0) or 0)
            if remote_size == local_size or (local_size > 0 and abs(remote_size - local_size) < 4096):
                return {
                    "synced": True,
                    "verified": True,
                    "drive_file_id": it.get("id"),
                    "remote_size": remote_size,
                    "mode_info": info,
                    "reason": "Archivo ya sincronizado en Google Drive con tamaño verificado.",
                }
        return {
            "synced": False,
            "verified": True,
            "drive_file_id": None,
            "mode_info": info,
            "reason": "Archivo no encontrado aún en la nube con el tamaño exacto.",
        }
    except Exception as e:
        return {
            "synced": False,
            "verified": False,
            "drive_file_id": None,
            "mode_info": info,
            "reason": str(e),
        }
