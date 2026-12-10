#!/usr/bin/env python3
"""Owner-Only Master Password + 2FA TOTP (RFC 6238) authentication module.

Zero external dependencies (Python stdlib only):
- PBKDF2-SHA256 (310,000 iterations) with constant-time comparison
- RFC 6238 TOTP (HMAC-SHA1, 6 digits, 30s period, +/-1 step window)
- HMAC-SHA256 signed Base64URL session tokens
- Fail-closed if OWNER_PASSWORD_HASH / OWNER_TOTP_SECRET / AUTH_SESSION_SECRET are missing
- Built-in rate limiting (max 5 failed attempts per 15 minutes)
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import struct
import sys
import time
import urllib.parse
from typing import Dict, List, Optional, Tuple

PBKDF2_ITERATIONS = 310_000
TOTP_STEP_SEC = 30
TOTP_DIGITS = 6
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SEC = 15 * 60


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iters_s, salt_hex, hash_hex = stored_hash.strip().split("$")
        if algo != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def generate_totp_secret() -> str:
    """Generate 160-bit Base32 secret compatible with Google Authenticator / Authy."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at(base32_secret: str, counter: int) -> str:
    padded = base32_secret.strip().upper().replace(" ", "")
    padded += "=" * ((8 - len(padded) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** TOTP_DIGITS)).zfill(TOTP_DIGITS)


def verify_totp(code: str, base32_secret: str, window_steps: int = 1, now: Optional[float] = None) -> bool:
    clean = code.strip().replace(" ", "")
    if len(clean) != TOTP_DIGITS or not clean.isdigit():
        return False
    t = int((now if now is not None else time.time()) // TOTP_STEP_SEC)
    for delta in range(-window_steps, window_steps + 1):
        try:
            expected = _totp_at(base32_secret, t + delta)
            if hmac.compare_digest(clean, expected):
                return True
        except Exception:
            return False
    return False


def build_otpauth_uri(secret: str, account: str = "owner", issuer: str = "Matiascyt-Stream-Agent") -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    iss = urllib.parse.quote(issuer)
    return f"otpauth://totp/{label}?secret={secret}&issuer={iss}&algorithm=SHA1&digits=6&period=30"


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def create_session_token(session_secret: str, ttl_hours: int = 168, now: Optional[float] = None) -> str:
    iat = int(now if now is not None else time.time())
    payload = {"sub": "owner", "iat": iat, "exp": iat + ttl_hours * 3600}
    body = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64u_encode(hmac.new(session_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_session_token(token: str, session_secret: str, now: Optional[float] = None) -> Optional[Dict]:
    try:
        body, sig = token.strip().split(".")
        expected_sig = _b64u_encode(
            hmac.new(session_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected_sig):
            return None
        payload = json.loads(_b64u_decode(body).decode("utf-8"))
        t_now = int(now if now is not None else time.time())
        if payload.get("sub") != "owner" or int(payload.get("exp", 0)) <= t_now:
            return None
        return payload
    except Exception:
        return None


class OwnerAuthGate:
    """Fail-closed owner authentication gate with rate limiting."""

    def __init__(self):
        self._failures: Dict[str, List[float]] = {}

    def is_configured(self) -> bool:
        return bool(
            os.environ.get("OWNER_PASSWORD_HASH", "").strip()
            and os.environ.get("OWNER_TOTP_SECRET", "").strip()
            and os.environ.get("AUTH_SESSION_SECRET", "").strip()
        )

    def _check_rate_limit(self, key: str, now: float) -> bool:
        cutoff = now - RATE_LIMIT_WINDOW_SEC
        recent = [t for t in self._failures.get(key, []) if t > cutoff]
        self._failures[key] = recent
        return len(recent) < RATE_LIMIT_MAX_ATTEMPTS

    def authenticate(self, password: str, totp_code: str, client_id: str = "local") -> Tuple[bool, str, Optional[str]]:
        if not self.is_configured():
            return False, "503: Autenticación no configurada (fail-closed). Ejecutá: python -m agent.owner_auth setup", None
        now = time.time()
        if not self._check_rate_limit(client_id, now):
            return False, "429: Demasiados intentos fallidos. Esperá 15 minutos.", None

        pw_ok = verify_password(password, os.environ["OWNER_PASSWORD_HASH"])
        totp_ok = verify_totp(totp_code, os.environ["OWNER_TOTP_SECRET"], now=now)
        if not (pw_ok and totp_ok):
            self._failures.setdefault(client_id, []).append(now)
            return False, "401: Contraseña maestra o código 2FA incorrecto.", None

        self._failures.pop(client_id, None)
        ttl = int(os.environ.get("AUTH_SESSION_TTL_HOURS", "168"))
        token = create_session_token(os.environ["AUTH_SESSION_SECRET"], ttl_hours=ttl, now=now)
        return True, "OK", token

    def require_interactive_2fa(self, action_name: str = "operación protegida"):
        if not self.is_configured():
            raise PermissionError(
                f"Acceso bloqueado (fail-closed) para '{action_name}'. "
                "Configurá OWNER_PASSWORD_HASH, OWNER_TOTP_SECRET y AUTH_SESSION_SECRET "
                "con: python -m agent.owner_auth setup"
            )
        print(f"\n=== SEGURIDAD PROPIETARIO (Contraseña Maestra + 2FA) — {action_name} ===")
        pw = getpass.getpass("Contraseña maestra: ")
        code = input("Código 2FA (6 dígitos de Google Authenticator / Authy): ").strip()
        ok, msg, _ = self.authenticate(pw, code, client_id="cli")
        if not ok:
            raise PermissionError(msg)
        print("Autenticación 2FA verificada.\n")


def run_setup_cli():
    print("=== CONFIGURACIÓN LOCAL DE SEGURIDAD (Contraseña Maestra + 2FA TOTP) ===")
    pw1 = getpass.getpass("Ingresá tu Contraseña Maestra: ")
    pw2 = getpass.getpass("Confirmá tu Contraseña Maestra: ")
    if not pw1 or pw1 != pw2:
        print("Error: las contraseñas no coinciden o están vacías.")
        sys.exit(1)
    pw_hash = hash_password(pw1)
    totp_secret = generate_totp_secret()
    sess_secret = secrets.token_hex(32)
    uri = build_otpauth_uri(totp_secret)

    print("\nCopiá estas variables en tu archivo local .env (NUNCA lo subas a Git):\n")
    print(f"OWNER_PASSWORD_HASH={pw_hash}")
    print(f"OWNER_TOTP_SECRET={totp_secret}")
    print(f"AUTH_SESSION_SECRET={sess_secret}")
    print("AUTH_SESSION_TTL_HOURS=168")
    print(f"\nURI para Google Authenticator / Authy:\n{uri}\n")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "setup":
        run_setup_cli()
    else:
        print("Uso: python -m agent.owner_auth setup")
