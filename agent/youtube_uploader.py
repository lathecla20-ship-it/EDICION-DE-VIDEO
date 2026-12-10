#!/usr/bin/env python3
"""Phase 5: Secure YouTube Data API v3 uploader (OAuth 2.0, ALWAYS PRIVATE).

Security & Policy Guarantees:
- Uses ONLY official YouTube Data API v3 OAuth 2.0 (never passwords or browser cookies)
- Minimal scope: https://www.googleapis.com/auth/youtube.upload
- Stores tokens securely in OS keyring (Windows Credential Manager / DPAPI)
- Separate token per channel ('finanzas' and 'ia') so channels are never mixed
- HARDCODED privacyStatus='private', notifySubscribers=False, NO thumbnail upload
"""
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

import keyring
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

UPLOAD_SCOPE = ["https://www.googleapis.com/auth/youtube.upload"]
ENFORCED_PRIVACY = "private"  # REGLA ABSOLUTA: INMUTABLE


class YouTubePrivateUploader:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.ycfg = cfg["youtube"]
        self.service_name = self.ycfg.get("keyring_service", "matiascyt_stream_agent_youtube")

    def _token_key(self, channel_key: str) -> str:
        if channel_key not in ("finanzas", "ia"):
            raise ValueError(f"Canal desconocido: {channel_key}. Debe ser 'finanzas' o 'ia'.")
        return f"oauth_token_{channel_key}"

    def _fallback_token_path(self, channel_key: str) -> Path:
        p = Path.home() / ".secrets" / "matiascyt_stream_agent"
        p.mkdir(parents=True, exist_ok=True)
        return p / f"{self._token_key(channel_key)}.json"

    def _read_token_raw(self, channel_key: str) -> Optional[str]:
        try:
            raw = keyring.get_password(self.service_name, self._token_key(channel_key))
            if raw:
                return raw
        except Exception:
            pass
        fp = self._fallback_token_path(channel_key)
        return fp.read_text(encoding="utf-8") if fp.exists() else None

    def _save_token_raw(self, channel_key: str, raw_json: str):
        try:
            keyring.set_password(self.service_name, self._token_key(channel_key), raw_json)
            return
        except Exception:
            pass
        fp = self._fallback_token_path(channel_key)
        fp.write_text(raw_json, encoding="utf-8")
        try:
            os.chmod(fp, 0o600)
        except OSError:
            pass

    def load_credentials(self, channel_key: str) -> Optional[Credentials]:
        raw = self._read_token_raw(channel_key)
        if not raw:
            return None
        info = json.loads(raw)
        creds = Credentials.from_authorized_user_info(info, scopes=UPLOAD_SCOPE)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self._save_token_raw(channel_key, creds.to_json())
        return creds if (creds and creds.valid) else None

    def authorize_channel_interactive(self, channel_key: str, client_secrets_path: Optional[str] = None) -> bool:
        """Run official Google OAuth 2.0 Desktop flow so Matías selects the target channel in browser."""
        secrets = client_secrets_path or os.environ.get(self.ycfg.get("client_secrets_env", "YOUTUBE_CLIENT_SECRETS_FILE"))
        if not secrets or not Path(secrets).exists():
            raise FileNotFoundError(
                "No se encontró client_secrets.json. Configurá la variable de entorno "
                "YOUTUBE_CLIENT_SECRETS_FILE apuntando al JSON OAuth de escritorio de Google Cloud."
            )
        ch_name = self.cfg["channels"][channel_key]["display_name"]
        print(f"\n=== AUTORIZACIÓN YOUTUBE OAUTH 2.0 ({ch_name}) ===")
        print("Se abrirá tu navegador oficial de Google.")
        print(f"Seleccioná ÚNICAMENTE el canal: {ch_name} y aceptá el permiso 'youtube.upload'.\n")
        flow = InstalledAppFlow.from_client_secrets_file(secrets, scopes=UPLOAD_SCOPE)
        creds = flow.run_local_server(port=0)
        self._save_token_raw(channel_key, creds.to_json())
        print(f"Token guardado de forma segura para '{channel_key}'.")
        return True

    def is_authorized(self, channel_key: str) -> bool:
        return self.load_credentials(channel_key) is not None

    def upload_private(
        self,
        video_path: Path,
        channel_key: str,
        title: str,
        description: str,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, str]:
        """Upload video to YouTube strictly as PRIVATE (notifySubscribers=False)."""
        if not video_path.exists():
            raise FileNotFoundError(f"Video no encontrado: {video_path}")

        creds = self.load_credentials(channel_key)
        if not creds:
            raise RuntimeError(
                f"Canal '{channel_key}' no autorizado aún. Ejecutá: "
                f"python -m agent.youtube_uploader authorize {channel_key}"
            )

        ch_cfg = self.cfg["channels"][channel_key]
        youtube = build("youtube", "v3", credentials=creds)

        body = {
            "snippet": {
                "title": title[:100],
                "description": description[:5000],
                "tags": (tags or [])[:15],
                "categoryId": str(ch_cfg.get("youtube_category_id", "27")),
                "defaultLanguage": ch_cfg.get("language", "es"),
                "defaultAudioLanguage": ch_cfg.get("language", "es"),
            },
            "status": {
                "privacyStatus": ENFORCED_PRIVACY,  # SIEMPRE PRIVADO
                "selfDeclaredMadeForKids": False,
            },
        }

        media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
        request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
            notifySubscribers=False,  # REGLA ABSOLUTA: sin notificaciones
        )

        response = None
        while response is None:
            status, response = request.next_chunk()

        video_id = response["id"]
        returned_privacy = response.get("status", {}).get("privacyStatus", "")
        if returned_privacy != ENFORCED_PRIVACY:
            raise RuntimeError(
                f"ALERTA DE SEGURIDAD: YouTube devolvió privacyStatus='{returned_privacy}' en lugar de 'private'!"
            )

        return {
            "video_id": video_id,
            "url": f"https://youtu.be/{video_id}",
            "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
            "privacy_verified": returned_privacy,
            "channel_key": channel_key,
        }


if __name__ == "__main__":
    import yaml
    from agent.owner_auth import OwnerAuthGate

    cfg = yaml.safe_load(Path("agent/config.yaml").read_text(encoding="utf-8"))
    up = YouTubePrivateUploader(cfg)
    if len(sys.argv) >= 3 and sys.argv[1] == "authorize":
        OwnerAuthGate().require_interactive_2fa(f"Autorizar canal YouTube '{sys.argv[2]}'")
        secrets_arg = sys.argv[3] if len(sys.argv) >= 4 else None
        up.authorize_channel_interactive(sys.argv[2], secrets_arg)
    elif len(sys.argv) >= 2 and sys.argv[1] == "status":
        for ch in ("finanzas", "ia"):
            print(f"Canal '{ch}': {'AUTORIZADO' if up.is_authorized(ch) else 'PENDIENTE DE AUTORIZACIÓN'}")
    else:
        print("Uso: python -m agent.youtube_uploader [status | authorize <finanzas|ia> [client_secrets.json]]")
