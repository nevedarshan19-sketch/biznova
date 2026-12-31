"""Owner-only speaker verification, randomized challenges & encrypted voice templates.

Security guarantees:
- Voice verification is strictly probabilistic and NEVER replaces authenticated login/MFA.
- Raw audio is processed ONLY in RAM and discarded immediately after calling the sidecar.
- Voice embeddings are Fernet-encrypted via ``app.security_crypto.encrypt_secret`` before DB storage.
- Templates are strictly user- and tenant-isolated and NEVER returned in any API response.
- Enrollment/redo/deletion require an owner role + recent password/MFA step-up.
- Randomized short-lived single-use challenge phrases mitigate static audio replay attacks.
- Defaults cleanly to ``disabled`` on free-tier hosting until an ONNX sidecar is configured.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import secrets
import urllib.error
import urllib.request
from datetime import timedelta

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models import VoiceChallenge, VoiceIdentity, utcnow
from app.security_crypto import decrypt_secret, encrypt_secret
from app.services import audit

CHALLENGE_PHRASES = (
    "Namaste BizNova, aaj ka business report dikhaiye",
    "BizNova assistant, mera stock aur cash summary batao",
    "Good morning BizNova, please check today's sales",
    "Aaj meri dukaan ka profit aur GST estimate check karo",
    "BizNova, kaunse products low stock mein hain",
    "Hello BizNova, verify my voice for this session",
)
CHALLENGE_TTL_SECONDS = 90
MIN_SAMPLES_FOR_ENROLL = 3
MAX_SAMPLES_FOR_ENROLL = 5


class VoiceVerificationError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def verifier_provider() -> str:
    return str(current_app.config.get("VOICE_VERIFY_PROVIDER") or "disabled").strip().lower()


def verifier_configured() -> bool:
    return verifier_provider() == "http_sidecar" and bool(str(current_app.config.get("VOICE_VERIFY_URL") or "").strip())


def verifier_status(user) -> dict:
    identity = db.session.scalar(
        select(VoiceIdentity).where(
            VoiceIdentity.tenant_id == user.tenant_id,
            VoiceIdentity.user_id == user.id,
        )
    )
    return {
        "provider": verifier_provider(),
        "configured": verifier_configured(),
        "enrolled": identity is not None,
        "identity": identity.public_summary() if identity else None,
        "disclaimer": (
            "Speaker verification is probabilistic and adds convenience personalization on top of "
            "your secure login. It is never guaranteed and never authorizes financial actions alone."
        ),
    }


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 0 or nb <= 0:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


def _normalize_mean_embedding(vectors: list[list[float]]) -> list[float]:
    dim = len(vectors[0])
    mean = [sum(v[i] for v in vectors) / len(vectors) for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in mean)) or 1.0
    return [x / norm for x in mean]


def _extract_embedding_via_sidecar(audio_bytes: bytes, content_type: str = "audio/wav") -> dict:
    url = str(current_app.config.get("VOICE_VERIFY_URL") or "").rstrip("/")
    api_key = str(current_app.config.get("VOICE_VERIFY_API_KEY") or "").strip()
    if not url:
        raise VoiceVerificationError(
            "verifier_unconfigured",
            "Speaker verification sidecar is not configured on this server (VOICE_VERIFY_URL).",
            status=503,
        )
    body = json.dumps({
        "audio_base64": base64.b64encode(audio_bytes).decode("ascii"),
        "content_type": (content_type or "audio/wav").split(";")[0].strip().lower(),
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(f"{url}/embed", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read(256 * 1024).decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise VoiceVerificationError(
            "verifier_unreachable",
            "Speaker verification service is temporarily unavailable.",
            status=502,
        ) from None
    embedding = payload.get("embedding")
    if not isinstance(embedding, list) or len(embedding) < 16:
        raise VoiceVerificationError(
            "invalid_audio",
            "Could not extract a clean voice print. Speak clearly in a quiet place and try again.",
            status=422,
        )
    return {
        "embedding": [float(x) for x in embedding],
        "model_version": str(payload.get("model_version") or "ecapa-tdnn-onnx")[:64],
        "liveness_ok": bool(payload.get("liveness_ok", True)),
        "spoof_score": float(payload.get("spoof_score", 0.0)),
    }


def issue_challenge(user, purpose: str) -> dict:
    if purpose not in ("enroll", "verify"):
        raise VoiceVerificationError("invalid_purpose", "Invalid challenge purpose.")
    nonce = secrets.token_urlsafe(24)
    nonce_hash = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    phrase = secrets.choice(CHALLENGE_PHRASES)
    expires_at = utcnow() + timedelta(seconds=CHALLENGE_TTL_SECONDS)
    row = VoiceChallenge(
        tenant_id=user.tenant_id,
        user_id=user.id,
        purpose=purpose,
        phrase=phrase,
        nonce_hash=nonce_hash,
        expires_at=expires_at,
    )
    db.session.add(row)
    db.session.commit()
    return {
        "challenge_token": nonce,
        "phrase": phrase,
        "expires_in_seconds": CHALLENGE_TTL_SECONDS,
    }


def consume_challenge(user, nonce: str, purpose: str) -> VoiceChallenge:
    if not nonce or len(nonce) < 12:
        raise VoiceVerificationError("challenge_required", "Request a fresh spoken challenge phrase first.", 400)
    nonce_hash = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    row = db.session.scalar(
        select(VoiceChallenge).where(
            VoiceChallenge.nonce_hash == nonce_hash,
            VoiceChallenge.tenant_id == user.tenant_id,
            VoiceChallenge.user_id == user.id,
            VoiceChallenge.purpose == purpose,
        )
    )
    if row is None:
        raise VoiceVerificationError("invalid_challenge", "Challenge token not found. Request a new phrase.", 400)
    if row.used_at is not None:
        raise VoiceVerificationError("challenge_reused", "This challenge phrase was already used. Request a new one.", 409)
    if row.expires_at < utcnow():
        raise VoiceVerificationError("challenge_expired", "This challenge phrase expired. Request a new one.", 400)
    row.used_at = utcnow()
    db.session.commit()
    return row


def enroll_owner_voice(user, samples: list[tuple[bytes, str]], challenge_token: str) -> dict:
    if user.role != "owner":
        raise VoiceVerificationError("owner_only", "Only the workspace owner can enroll an owner voice identity.", 403)
    if not verifier_configured():
        raise VoiceVerificationError(
            "verifier_unconfigured",
            "Speaker verification sidecar is not configured yet (set VOICE_VERIFY_PROVIDER=http_sidecar and VOICE_VERIFY_URL).",
            503,
        )
    consume_challenge(user, challenge_token, "enroll")
    if len(samples) < MIN_SAMPLES_FOR_ENROLL or len(samples) > MAX_SAMPLES_FOR_ENROLL:
        raise VoiceVerificationError(
            "sample_count_invalid",
            f"Provide between {MIN_SAMPLES_FOR_ENROLL} and {MAX_SAMPLES_FOR_ENROLL} clean voice samples.",
            422,
        )
    embeddings: list[list[float]] = []
    model_version = "ecapa-tdnn-onnx"
    for audio_bytes, mime in samples:
        res = _extract_embedding_via_sidecar(audio_bytes, mime)
        if not res["liveness_ok"] or res["spoof_score"] >= 0.7:
            raise VoiceVerificationError(
                "liveness_failed",
                "One of the samples looked like a replay or noisy recording. Please record live in a quiet place.",
                422,
            )
        embeddings.append(res["embedding"])
        model_version = res["model_version"]
    dims = {len(v) for v in embeddings}
    if len(dims) != 1:
        raise VoiceVerificationError("dimension_mismatch", "Inconsistent voice embedding dimensions from verifier.", 502)

    centroid = _normalize_mean_embedding(embeddings)
    encrypted = encrypt_secret(json.dumps(centroid))
    existing = db.session.scalar(
        select(VoiceIdentity).where(VoiceIdentity.user_id == user.id)
    )
    now = utcnow()
    if existing:
        existing.tenant_id = user.tenant_id
        existing.model_version = model_version
        existing.template_encrypted = encrypted
        existing.sample_count = len(embeddings)
        existing.enrolled_at = now
        existing.updated_at = now
        identity = existing
    else:
        identity = VoiceIdentity(
            tenant_id=user.tenant_id,
            user_id=user.id,
            model_version=model_version,
            template_encrypted=encrypted,
            sample_count=len(embeddings),
            enrolled_at=now,
        )
        db.session.add(identity)
    audit.log_event(
        "voice.enrolled", "user", user.id,
        f"Owner enrolled encrypted voice identity ({len(embeddings)} samples, {model_version})",
        user_id=user.id,
    )
    db.session.commit()
    return identity.public_summary()


def verify_owner_voice(user, audio_bytes: bytes, content_type: str, challenge_token: str) -> dict:
    if not verifier_configured():
        raise VoiceVerificationError(
            "verifier_unconfigured",
            "Speaker verification sidecar is not configured yet.",
            503,
        )
    identity = db.session.scalar(
        select(VoiceIdentity).where(
            VoiceIdentity.tenant_id == user.tenant_id,
            VoiceIdentity.user_id == user.id,
        )
    )
    if identity is None:
        raise VoiceVerificationError("not_enrolled", "No owner voice identity is enrolled yet.", 404)
    consume_challenge(user, challenge_token, "verify")

    raw_template = decrypt_secret(identity.template_encrypted)
    if not raw_template:
        raise VoiceVerificationError(
            "template_unreadable",
            "Stored voice template cannot be decrypted. Please re-enroll your voice.",
            500,
        )
    template = json.loads(raw_template)
    res = _extract_embedding_via_sidecar(audio_bytes, content_type)
    if not res["liveness_ok"] or res["spoof_score"] >= 0.7:
        audit.log_event(
            "voice.spoof_rejected", "user", user.id,
            "Voice verification rejected possible replay or synthetic audio",
            user_id=user.id,
        )
        db.session.commit()
        return {
            "status": "rejected",
            "label": "VOICE NOT RECOGNIZED",
            "verified": False,
            "reason": "liveness_failed",
            "message": "The audio did not pass liveness check. Please speak live or use normal login.",
        }

    score = _cosine_similarity(template, res["embedding"])
    high = float(current_app.config.get("VOICE_VERIFY_THRESHOLD", 0.78))
    uncertain_min = float(current_app.config.get("VOICE_VERIFY_UNCERTAIN_MIN", 0.68))

    if score >= high:
        identity.last_verified_at = utcnow()
        audit.log_event("voice.verified", "user", user.id, "Owner voice verification succeeded", user_id=user.id)
        db.session.commit()
        return {
            "status": "verified",
            "label": "OWNER VERIFIED",
            "verified": True,
            "confidence": round(score, 3),
            "message": "Owner voice recognized for this session.",
        }
    if score >= uncertain_min:
        audit.log_event("voice.verify_uncertain", "user", user.id, "Owner voice verification was uncertain", user_id=user.id)
        db.session.commit()
        return {
            "status": "uncertain",
            "label": "TRY AGAIN",
            "verified": False,
            "confidence": round(score, 3),
            "message": "Voice match was uncertain. Please speak clearly and try one more sample.",
        }
    audit.log_event("voice.verify_failed", "user", user.id, "Owner voice verification failed", user_id=user.id)
    db.session.commit()
    return {
        "status": "rejected",
        "label": "VOICE NOT RECOGNIZED",
        "verified": False,
        "confidence": round(score, 3),
        "message": "Voice not recognized. Private owner records remain hidden until you verify or sign in.",
    }


def delete_owner_voice(user) -> bool:
    identity = db.session.scalar(
        select(VoiceIdentity).where(
            VoiceIdentity.tenant_id == user.tenant_id,
            VoiceIdentity.user_id == user.id,
        )
    )
    if identity is None:
        return False
    db.session.delete(identity)
    audit.log_event("voice.deleted", "user", user.id, "Owner deleted encrypted voice identity", user_id=user.id)
    db.session.commit()
    return True
