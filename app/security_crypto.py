"""Authentication primitives with Argon2id, legacy-hash upgrade and TOTP MFA."""
import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

import qrcode

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from werkzeug.security import check_password_hash

from app.models.user import _hasher

MFA_ISSUER = "BizNova"
MFA_PERIOD = 30
MFA_DIGITS = 6


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash:
        return False
    if password_hash.startswith("$argon2"):
        try:
            return _hasher.verify(password_hash, password)
        except (VerificationError, VerifyMismatchError, InvalidHashError):
            return False
    try:
        return check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        return False


def needs_rehash(password_hash: str) -> bool:
    if not password_hash or not password_hash.startswith("$argon2"):
        return True
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def normalize_base32(secret: str) -> bytes:
    cleaned = (secret or "").strip().replace(" ", "").upper()
    cleaned += "=" * ((8 - len(cleaned) % 8) % 8)
    return base64.b32decode(cleaned)


def totp_code(secret: str, timestamp: int | None = None, period: int = MFA_PERIOD, digits: int = MFA_DIGITS) -> str:
    counter = int((time.time() if timestamp is None else timestamp) // period)
    key = normalize_base32(secret)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def verify_totp(secret: str, code: str, now: int | None = None, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if len(code) != MFA_DIGITS or not code.isdigit():
        return False
    current = int(time.time() if now is None else now)
    ok = False
    for step in range(-window, window + 1):
        candidate = totp_code(secret, current + step * MFA_PERIOD)
        ok = hmac.compare_digest(candidate, code) or ok
    return ok


def provisioning_uri(secret: str, username: str, issuer: str = MFA_ISSUER) -> str:
    label = quote(f"{issuer}:{username}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={MFA_DIGITS}&period={MFA_PERIOD}"
    )


def qr_png_bytes(text: str) -> bytes:
    image = qrcode.make(text)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def generate_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    plain = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(count)]
    hashed = [_hasher.hash(code) for code in plain]
    return plain, hashed


def consume_recovery_code(code: str, hashed_codes: list[str]) -> tuple[bool, list[str]]:
    code = (code or "").strip().lower().replace(" ", "")
    remaining = list(hashed_codes)
    for index, hashed in enumerate(remaining):
        try:
            if _hasher.verify(hashed, code):
                remaining.pop(index)
                return True, remaining
        except (VerificationError, VerifyMismatchError, InvalidHashError):
            continue
    return False, remaining


def verify_user_mfa_or_recovery(user, code: str) -> bool:
    """Verify a TOTP code or consume one stored single-use recovery code."""
    import json
    secret = decrypt_secret(user.mfa_secret_encrypted)
    if secret and verify_totp(secret, code):
        return True
    if code and user.recovery_codes_hash:
        try:
            hashes = json.loads(user.recovery_codes_hash)
        except Exception:
            return False
        ok, remaining = consume_recovery_code(code, hashes)
        if ok:
            user.recovery_codes_hash = json.dumps(remaining)
            return True
    return False


# --- Authenticated encryption for provider credentials / MFA secrets ---
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, has_app_context


def _fernet() -> Fernet:
    configured = ""
    secret = "biznova-local-development-only"
    if has_app_context():
        configured = current_app.config.get("CREDENTIAL_ENCRYPTION_KEY", "") or ""
        secret = current_app.config.get("SECRET_KEY", secret) or secret
    if configured:
        raw = configured.encode("utf-8")
        try:
            return Fernet(raw)
        except Exception:
            return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw).digest()))
    derived = hashlib.sha256(("biznova-credential:" + secret).encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_secret(value: str) -> str:
    """Encrypt a sensitive value (never store plaintext provider secrets)."""
    if value is None:
        return ""
    return _fernet().encrypt(str(value).encode("utf-8")).decode("ascii")


def decrypt_secret(token: str | None) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""
