#!/usr/bin/env python3
"""Unit tests for Owner-Only Master Password + 2FA TOTP + Fail-Closed + Rate Limiting."""
import os
import secrets
import time

from agent.owner_auth import (
    OwnerAuthGate,
    _totp_at,
    build_otpauth_uri,
    create_session_token,
    generate_totp_secret,
    hash_password,
    verify_password,
    verify_session_token,
    verify_totp,
)


def main():
    # 1. Fail-closed when unconfigured
    for k in ("OWNER_PASSWORD_HASH", "OWNER_TOTP_SECRET", "AUTH_SESSION_SECRET"):
        os.environ.pop(k, None)
    gate = OwnerAuthGate()
    assert gate.is_configured() is False
    ok, msg, tok = gate.authenticate("any", "000000")
    assert ok is False and "503" in msg and tok is None

    # 2. Configure PBKDF2-SHA256 + RFC 6238 TOTP + HMAC session secret
    pw = "MiClaveMaestraSuperSegura!2026"
    pw_hash = hash_password(pw)
    assert pw_hash.startswith("pbkdf2_sha256$310000$")
    assert verify_password(pw, pw_hash) is True
    assert verify_password("otra", pw_hash) is False

    totp_sec = generate_totp_secret()
    sess_sec = secrets.token_hex(32)
    uri = build_otpauth_uri(totp_sec)
    assert uri.startswith("otpauth://totp/") and totp_sec in uri

    now = time.time()
    valid_code = _totp_at(totp_sec, int(now // 30))
    assert verify_totp(valid_code, totp_sec, now=now) is True
    assert verify_totp("000000" if valid_code != "000000" else "999999", totp_sec, now=now) is False

    os.environ["OWNER_PASSWORD_HASH"] = pw_hash
    os.environ["OWNER_TOTP_SECRET"] = totp_sec
    os.environ["AUTH_SESSION_SECRET"] = sess_sec
    assert gate.is_configured() is True

    # 3. Valid login produces verifiable HMAC-SHA256 session token
    ok, msg, tok = gate.authenticate(pw, valid_code, client_id="test_ok")
    assert ok is True and tok is not None
    payload = verify_session_token(tok, sess_sec)
    assert payload is not None and payload["sub"] == "owner"
    assert verify_session_token(tok + "x", sess_sec) is None

    # 4. Rate limit kicks in after 5 failed attempts (HTTP 429)
    for _ in range(5):
        ok, msg, _ = gate.authenticate("bad", "123456", client_id="brute")
        assert ok is False and "401" in msg
    ok, msg, _ = gate.authenticate(pw, valid_code, client_id="brute")
    assert ok is False and "429" in msg

    print("ALL OWNER-AUTH-2FA TESTS PASSED (100%)")


if __name__ == "__main__":
    main()
