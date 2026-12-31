"""Authenticated routes for BizNova Universal AI 3.0 (chat, streaming, memory, TTS/STT & voice identity)."""
from __future__ import annotations

import json
import time
from datetime import timedelta

from flask import (
    Blueprint,
    Response,
    current_app,
    g,
    jsonify,
    render_template,
    request,
    session,
    stream_with_context,
)
from sqlalchemy import select

from app.extensions import db
from app.models import (
    ASSISTANT_LANGUAGES,
    ASSISTANT_PERSONALITIES,
    AssistantConversation,
    AssistantMessage,
    UserAssistantPreference,
    VOICE_GENDERS,
    VOICE_PROVIDERS,
    VoiceIdentity,
    utcnow,
)
from app.security import client_ip, rate_limit_message, reserve_attempt
from app.security_crypto import verify_password, verify_user_mfa_or_recovery
from app.services import ai_engine, assistant, audit, speech, voice_assistant, voice_identity
from app.services.permissions import has_permission

bp = Blueprint("assistant", __name__, url_prefix="/assistant")

VOICE_SESSION_VERIFIED_KEY = "bn_voice_verified_at"
VOICE_SESSION_TTL_SECONDS = 30 * 60


@bp.before_request
def guard_access():
    user = getattr(g, "user", None)
    if request.endpoint == "assistant.voice_settings_page":
        if not user:
            from flask import redirect, url_for
            return redirect(url_for("auth.login", next="/assistant/voice-settings"))
        if not has_permission("assistant.view", user):
            from flask import abort
            abort(403, description="Your role does not allow accessing assistant settings.")
    elif not user:
        return jsonify({"ok": False, "error": "Sign in to use the assistant.", "code": "unauthenticated"}), 401
    elif not has_permission("assistant.view", user):
        return jsonify(
            {"ok": False, "error": "Your role does not allow using the assistant.", "code": "forbidden"}
        ), 403
    from app.services import commercial
    entitlement = commercial.effective_entitlements(user.tenant_id)
    if "assistant" not in entitlement.features:
        reason = "expired" if entitlement.is_expired else "plan"
        if request.endpoint == "assistant.voice_settings_page":
            from app.blueprints.guards import locked_response
            return locked_response(entitlement, "assistant", reason)
        message = (
            "Your free trial has expired. Choose a plan to keep using the business assistant."
            if reason == "expired" else
            f"The AI business assistant is not included in your current plan ({entitlement.plan_name})."
        )
        return jsonify({
            "ok": False, "code": "trial_expired" if reason == "expired" else "feature_locked",
            "error": message, "message": message, "feature": "assistant", "upgrade_url": "/billing",
        }), (402 if reason == "expired" else 403)
    return None


def _get_or_create_prefs(user) -> UserAssistantPreference:
    pref = db.session.scalar(
        select(UserAssistantPreference).where(UserAssistantPreference.user_id == user.id)
    )
    if pref is None:
        pref = UserAssistantPreference(
            tenant_id=user.tenant_id,
            user_id=user.id,
            language="auto",
            voice_gender="browser",
            voice_provider="browser",
            personality="friendly",
            speech_speed_bps=100,
            speech_pitch_bps=100,
            assistant_enabled=True,
            auto_speak=True,
            voice_verify_enabled=False,
            text_only=False,
        )
        db.session.add(pref)
        db.session.commit()
    return pref


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _is_voice_gate_satisfied(user, pref: UserAssistantPreference) -> bool:
    if not pref.voice_verify_enabled:
        return True
    enrolled = db.session.scalar(
        select(VoiceIdentity.id).where(
            VoiceIdentity.tenant_id == user.tenant_id,
            VoiceIdentity.user_id == user.id,
        )
    )
    if not enrolled:
        return True
    ts = session.get(VOICE_SESSION_VERIFIED_KEY)
    if not isinstance(ts, (int, float)):
        return False
    return (time.time() - float(ts)) <= VOICE_SESSION_TTL_SECONDS


def _require_step_up(user, payload: dict) -> bool:
    """Require recent password or MFA/recovery confirmation for voice-template mutations."""
    pw = str(payload.get("password") or "")
    mfa_code = str(payload.get("mfa_code") or "").strip()
    if user.mfa_enabled and mfa_code:
        if verify_user_mfa_or_recovery(user, mfa_code):
            return True
    if pw and verify_password(user.password_hash, pw):
        return True
    return False


def _load_or_create_conversation(user, conversation_id, language: str) -> AssistantConversation:
    if conversation_id:
        try:
            cid = int(conversation_id)
        except (TypeError, ValueError):
            cid = 0
        if cid > 0:
            conv = db.session.scalar(
                select(AssistantConversation).where(
                    AssistantConversation.id == cid,
                    AssistantConversation.tenant_id == user.tenant_id,
                    AssistantConversation.user_id == user.id,
                )
            )
            if conv is not None:
                return conv
    conv = AssistantConversation(
        tenant_id=user.tenant_id,
        user_id=user.id,
        language=language if language in ASSISTANT_LANGUAGES else "auto",
    )
    db.session.add(conv)
    db.session.flush()
    return conv


def _conversation_history(conv_id: int, limit: int = 12) -> list[dict]:
    rows = db.session.scalars(
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == conv_id)
        .order_by(AssistantMessage.id.desc())
        .limit(limit)
    ).all()
    rows.reverse()
    return [{"role": r.role, "content": r.content} for r in rows]


def _prune_old_conversations(tenant_id: int) -> None:
    days = max(1, int(current_app.config.get("AI_HISTORY_RETENTION_DAYS", 30) or 30))
    cutoff = utcnow() - timedelta(days=days)
    old = db.session.scalars(
        select(AssistantConversation).where(
            AssistantConversation.tenant_id == tenant_id,
            AssistantConversation.updated_at < cutoff,
        )
    ).all()
    for c in old:
        db.session.delete(c)


def _check_rate_limit(bucket: str, limit: int, window: int):
    decision = reserve_attempt(
        f"{bucket}:{getattr(g.user, 'id', 'anon')}:{client_ip()}",
        limit=max(1, int(limit)),
        window=max(1, int(window)),
    )
    if not decision.allowed:
        retry_after = max(1, int(decision.retry_after or 1))
        resp = jsonify({
            "ok": False,
            "error": rate_limit_message("Too many assistant requests.", retry_after),
            "code": "rate_limited",
            "retry_after": retry_after,
        })
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry_after)
        return resp
    return None


def _run_chat_turn(payload: dict) -> tuple[dict | None, Response | None]:
    if not assistant.assistant_enabled():
        return None, (jsonify({"ok": False, "error": "The AI assistant is disabled on this server.", "code": "disabled"}), 503)

    limited = _check_rate_limit(
        "assistant",
        current_app.config.get("ASSISTANT_RATE_LIMIT", 30),
        current_app.config.get("ASSISTANT_RATE_WINDOW_SECONDS", 60),
    )
    if limited is not None:
        return None, limited

    if not isinstance(payload, dict):
        return None, (jsonify({"ok": False, "error": "Send a JSON body with a 'message' field.", "code": "invalid_request"}), 400)
    message = payload.get("message")
    if not isinstance(message, str):
        return None, (jsonify({"ok": False, "error": "Message must be text.", "code": "invalid_request"}), 400)
    message = message.strip()
    if not message:
        return None, (jsonify({"ok": False, "error": "Type or say a question first.", "code": "empty_message"}), 400)
    if len(message) > assistant.MAX_MESSAGE_CHARS:
        return None, (jsonify({"ok": False, "error": f"Please keep each question under {assistant.MAX_MESSAGE_CHARS} characters.", "code": "message_too_long"}), 400)

    user = g.user
    pref = _get_or_create_prefs(user)
    if not bool(pref.assistant_enabled):
        return None, (jsonify({
            "ok": False,
            "error": "The assistant is disabled for your account. Enable it in AI & Voice settings.",
            "code": "disabled",
        }), 503)
    req_lang = str(payload.get("language") or pref.language or "auto").strip()
    if req_lang not in ASSISTANT_LANGUAGES:
        req_lang = "auto"
    personality = str(payload.get("personality") or pref.personality or "friendly").strip()
    if personality not in ASSISTANT_PERSONALITIES:
        personality = "friendly"

    allow_private = _is_voice_gate_satisfied(user, pref)
    persist = bool(payload.get("persist", True))
    conv = None
    history: list[dict] = []
    if persist:
        conv = _load_or_create_conversation(user, payload.get("conversation_id"), req_lang)
        history = _conversation_history(conv.id, limit=12)

    try:
        # Zero-cost local engine first: business data, safety, guides and all
        # Hindi/Marathi/Hinglish answers never call an external API.
        engine_result = voice_assistant.conversation_engine().answer(
            message,
            preferred_language=req_lang,
            allow_private_business=allow_private,
        )
        if engine_result is not None:
            result = engine_result
        elif ai_engine.llm_configured():
            # Optional free-form LLM path (explicitly configured by the server owner).
            # Native Gemini keeps the Universal AI tool loop; custom/OpenAI-compatible
            # endpoints keep the older sanitised-snapshot provider path.
            use_native_gemini = (
                ai_engine.llm_provider() == "gemini"
                and not str(current_app.config.get("AI_BASE_URL") or "").strip()
            )
            if use_native_gemini:
                result = ai_engine.generate_universal_answer(
                    message,
                    history=history,
                    preferred_language=req_lang,
                    personality=personality,
                    allow_private_business=allow_private,
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                )
            else:
                legacy_res = assistant.answer_question(message)
                result = {
                    **legacy_res,
                    "language": voice_assistant.detect_language(message, req_lang),
                    "tools_used": [],
                    "tokens_in": 0,
                    "tokens_out": 0,
                }
        else:
            legacy_res = assistant.answer_question(message)
            result = {
                **legacy_res,
                "language": voice_assistant.detect_language(message, req_lang),
                "tools_used": [],
                "tokens_in": 0,
                "tokens_out": 0,
            }
    except ai_engine.BudgetExceededError as exc:
        return None, (jsonify({"ok": False, "error": exc.message, "code": exc.code}), 429)
    except (ai_engine.AIEngineError, assistant.AssistantProviderError):
        return None, (jsonify({"ok": False, "error": assistant.PROVIDER_ERROR_MESSAGE, "code": "provider_unavailable"}), 502)
    except assistant.AssistantDisabledError:
        return None, (jsonify({"ok": False, "error": "The AI assistant is disabled on this server.", "code": "disabled"}), 503)

    if not result.get("speech_text"):
        result["speech_text"] = voice_assistant.prepare_speech_text(
            str(result.get("answer") or ""), str(result.get("language") or "en-IN")
        )

    if conv is not None:
        if not conv.title:
            conv.title = message[:68]
        conv.language = result.get("language") or req_lang
        conv.updated_at = utcnow()
        db.session.add(AssistantMessage(
            conversation_id=conv.id, tenant_id=user.tenant_id, role="user",
            content=message, language=ai_engine.detect_language(message, req_lang), source="user",
        ))
        db.session.add(AssistantMessage(
            conversation_id=conv.id, tenant_id=user.tenant_id, role="assistant",
            content=result.get("answer", ""), language=result.get("language"),
            source=result.get("source"), intent=result.get("intent"),
            tokens_in=int(result.get("tokens_in") or 0), tokens_out=int(result.get("tokens_out") or 0),
        ))
        _prune_old_conversations(user.tenant_id)
        db.session.commit()
        result["conversation_id"] = conv.id

    current_app.logger.info(json.dumps({
        "event": "assistant_query",
        "user_id": user.id,
        "intent": result.get("intent"),
        "source": result.get("source"),
        "lang": result.get("language"),
        "chars": len(message),
    }))
    return result, None


# --------------------------------------------------------------------------- status & chat


@bp.get("/status")
def status():
    payload = assistant.status_payload()
    pref = _get_or_create_prefs(g.user)
    global_enabled = bool(payload.get("enabled", False))
    user_enabled = bool(pref.assistant_enabled)
    effective_enabled = global_enabled and user_enabled
    if not effective_enabled:
        if global_enabled and not user_enabled:
            message = "The assistant is disabled for your account. Enable it in AI & Voice settings."
        else:
            message = payload.get("message") or "The assistant is disabled by the server configuration."
    else:
        message = payload.get("message")
    language_codes = list(voice_assistant.SUPPORTED_LANGUAGES)
    payload.update({
        "ok": True,
        "enabled": effective_enabled,
        "message": message,
        "configured": effective_enabled and ai_engine.llm_configured(),
        "provider": ai_engine.llm_provider() if (effective_enabled and ai_engine.llm_configured()) else None,
        "model": ai_engine.llm_model() if (effective_enabled and ai_engine.llm_configured()) else None,
        "streaming": bool(current_app.config.get("AI_STREAMING_ENABLED", True)),
        "search_configured": ai_engine.search_configured(),
        "search_provider": ai_engine.search_provider() if ai_engine.search_configured() else "none",
        "zero_cost_voice": True,
        "languages": [
            {"code": code, "label": voice_assistant.LANGUAGE_LABELS.get(code, code)}
            for code in language_codes
        ],
        "personalities": [
            {"code": "friendly", "label": "Friendly"},
            {"code": "professional", "label": "Professional"},
            {"code": "calm", "label": "Calm"},
            {"code": "energetic", "label": "Energetic"},
        ],
        "preferences": pref.to_dict(),
        "speech": speech.speech_status(),
        "voice_identity": voice_identity.verifier_status(g.user),
        "voice_verified": _is_voice_gate_satisfied(g.user, pref),
    })
    return jsonify(payload), 200


@bp.post("/chat")
def chat():
    result, err = _run_chat_turn(request.get_json(silent=True))
    if err is not None:
        return err
    return jsonify({
        "ok": True,
        **result,
        "configured": ai_engine.llm_configured(),
        "quick_questions": list(assistant.QUICK_QUESTIONS),
    }), 200


@bp.post("/chat/stream")
def chat_stream():
    result, err = _run_chat_turn(request.get_json(silent=True))
    if err is not None:
        return err
    return Response(
        stream_with_context(ai_engine.stream_sse_chunks(result)),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------- conversations


@bp.get("/conversations")
def list_conversations():
    convs = db.session.scalars(
        select(AssistantConversation)
        .where(
            AssistantConversation.tenant_id == g.user.tenant_id,
            AssistantConversation.user_id == g.user.id,
        )
        .order_by(AssistantConversation.updated_at.desc(), AssistantConversation.id.desc())
        .limit(30)
    ).all()
    return jsonify({
        "ok": True,
        "conversations": [
            {
                "id": c.id,
                "title": c.title or "New conversation",
                "language": c.language,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in convs
        ],
    }), 200


@bp.post("/conversations")
def create_conversation():
    payload = request.get_json(silent=True) or {}
    lang = str(payload.get("language") or "auto").strip()
    conv = AssistantConversation(
        tenant_id=g.user.tenant_id,
        user_id=g.user.id,
        language=lang if lang in ASSISTANT_LANGUAGES else "auto",
    )
    db.session.add(conv)
    db.session.commit()
    return jsonify({"ok": True, "id": conv.id, "title": "New conversation"}), 201


@bp.get("/conversations/<int:conv_id>")
def get_conversation(conv_id: int):
    conv = db.session.scalar(
        select(AssistantConversation).where(
            AssistantConversation.id == conv_id,
            AssistantConversation.tenant_id == g.user.tenant_id,
            AssistantConversation.user_id == g.user.id,
        )
    )
    if conv is None:
        return jsonify({"ok": False, "error": "Conversation not found."}), 404
    msgs = db.session.scalars(
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == conv.id, AssistantMessage.tenant_id == g.user.tenant_id)
        .order_by(AssistantMessage.id.asc())
        .limit(100)
    ).all()
    return jsonify({
        "ok": True,
        "conversation": {
            "id": conv.id,
            "title": conv.title or "New conversation",
            "language": conv.language,
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "language": m.language,
                    "source": m.source,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in msgs
            ],
        },
    }), 200


@bp.delete("/conversations/<int:conv_id>")
def delete_conversation(conv_id: int):
    conv = db.session.scalar(
        select(AssistantConversation).where(
            AssistantConversation.id == conv_id,
            AssistantConversation.tenant_id == g.user.tenant_id,
            AssistantConversation.user_id == g.user.id,
        )
    )
    if conv is None:
        return jsonify({"ok": False, "error": "Conversation not found."}), 404
    db.session.delete(conv)
    audit.log_event("assistant.conversation_deleted", "assistant_conversation", conv_id, "Deleted assistant conversation", user_id=g.user.id)
    db.session.commit()
    return jsonify({"ok": True}), 200


# --------------------------------------------------------------------------- preferences


@bp.get("/preferences")
def get_preferences():
    pref = _get_or_create_prefs(g.user)
    return jsonify({"ok": True, "preferences": pref.to_dict()}), 200


@bp.post("/preferences")
def update_preferences():
    payload = request.get_json(silent=True) or {}
    pref = _get_or_create_prefs(g.user)
    if "language" in payload and payload["language"] in ASSISTANT_LANGUAGES:
        pref.language = payload["language"]
    if "voice_gender" in payload and payload["voice_gender"] in VOICE_GENDERS:
        pref.voice_gender = payload["voice_gender"]
    if "voice_provider" in payload and payload["voice_provider"] in VOICE_PROVIDERS:
        pref.voice_provider = payload["voice_provider"]
    if "voice_id" in payload:
        pref.voice_id = str(payload["voice_id"] or "").strip()[:80] or None
    if "personality" in payload and payload["personality"] in ASSISTANT_PERSONALITIES:
        pref.personality = payload["personality"]
    if "speech_speed" in payload:
        try:
            bps = int(round(float(payload["speech_speed"]) * 100))
            pref.speech_speed_bps = max(75, min(150, bps))
        except (TypeError, ValueError):
            pass
    if "speech_pitch" in payload:
        try:
            bps = int(round(float(payload["speech_pitch"]) * 100))
            pref.speech_pitch_bps = max(50, min(150, bps))
        except (TypeError, ValueError):
            pass
    if "assistant_enabled" in payload:
        pref.assistant_enabled = _as_bool(payload["assistant_enabled"])
    if "auto_speak" in payload:
        pref.auto_speak = _as_bool(payload["auto_speak"])
    if "text_only" in payload:
        pref.text_only = _as_bool(payload["text_only"])
    if "voice_verify_enabled" in payload:
        pref.voice_verify_enabled = _as_bool(payload["voice_verify_enabled"])
    db.session.commit()
    return jsonify({"ok": True, "preferences": pref.to_dict()}), 200


# --------------------------------------------------------------------------- server TTS / STT


@bp.post("/tts")
def tts_synthesize():
    """Optional offline Piper TTS. Browser SpeechSynthesis is the first fallback."""
    limited = _check_rate_limit("assistant_tts", 25, 60)
    if limited is not None:
        return limited
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Text is required.", "code": "empty_text"}), 400
    text = text[:speech.MAX_TTS_CHARS]
    pref = _get_or_create_prefs(g.user)
    raw_lang = str(payload.get("language") or pref.language or "auto").strip()
    lang = voice_assistant.detect_language(text, raw_lang) if raw_lang == "auto" else raw_lang
    if lang not in voice_assistant.SPOKEN_LANGUAGES:
        lang = voice_assistant.DEFAULT_LANGUAGE
    provider = str(payload.get("voice_provider") or payload.get("provider") or pref.voice_provider or "browser").strip().lower()
    if provider != "piper":
        return jsonify({
            "ok": False,
            "error": "Use the browser's built-in speech synthesis for zero-cost playback.",
            "code": "use_browser_tts",
            "fallback": "browser",
        }), 503
    voice_id = str(payload.get("voice_id") or pref.voice_id or "").strip() or None
    try:
        speed = float(payload.get("speed") or (pref.speech_speed_bps / 100.0))
    except (TypeError, ValueError):
        speed = pref.speech_speed_bps / 100.0
    try:
        pitch = float(payload.get("pitch") or (pref.speech_pitch_bps / 100.0))
    except (TypeError, ValueError):
        pitch = pref.speech_pitch_bps / 100.0
    try:
        audio_bytes, mime = speech.synthesize_speech(
            text,
            language=lang,
            speed=speed,
            pitch=pitch,
            voice_id=voice_id,
            provider="piper",
            tenant_id=g.user.tenant_id,
            user_id=g.user.id,
        )
    except speech.SpeechProviderError as exc:
        status = 503 if exc.code in ("use_browser_tts", "piper_unavailable") else 502
        return jsonify({
            "ok": False,
            "error": exc.message,
            "code": exc.code,
            "fallback": "browser",
        }), status
    return Response(audio_bytes, mimetype=mime, headers={"Cache-Control": "no-store"})


@bp.post("/stt")
def stt_transcribe():
    """Server-side STT is disabled: browser recognition or text input only (₹0)."""
    limited = _check_rate_limit("assistant_stt", 20, 60)
    if limited is not None:
        return limited
    return jsonify({
        "ok": False,
        "error": "Server speech recognition is disabled to keep recurring cost at ₹0. Use the browser microphone or type instead.",
        "code": "use_browser_stt",
        "fallback": "browser",
    }), 503


# --------------------------------------------------------------------------- owner voice identity


@bp.get("/voice/status")
def voice_status():
    pref = _get_or_create_prefs(g.user)
    return jsonify({
        "ok": True,
        **voice_identity.verifier_status(g.user),
        "voice_verified": _is_voice_gate_satisfied(g.user, pref),
    }), 200


@bp.post("/voice/challenge")
def voice_challenge():
    limited = _check_rate_limit("voice_challenge", 12, 60)
    if limited is not None:
        return limited
    payload = request.get_json(silent=True) or {}
    purpose = str(payload.get("purpose") or "verify").strip().lower()
    if purpose == "enroll" and g.user.role != "owner":
        return jsonify({"ok": False, "error": "Only the workspace owner can enroll an owner voice identity."}), 403
    try:
        return jsonify({"ok": True, **voice_identity.issue_challenge(g.user, purpose)}), 200
    except voice_identity.VoiceVerificationError as exc:
        return jsonify({"ok": False, "error": exc.message, "code": exc.code}), exc.status


@bp.post("/voice/enroll")
def voice_enroll():
    if g.user.role != "owner":
        return jsonify({"ok": False, "error": "Only the workspace owner can enroll an owner voice identity."}), 403
    limited = _check_rate_limit("voice_enroll", 5, 300)
    if limited is not None:
        return limited
    if not _require_step_up(g.user, {"password": request.form.get("password"), "mfa_code": request.form.get("mfa_code")}):
        return jsonify({"ok": False, "error": "Confirm your password (or MFA code) to enroll or replace your voice identity.", "code": "step_up_required"}), 403
    challenge_token = str(request.form.get("challenge_token") or "")
    files = request.files.getlist("samples")
    samples = []
    for f in files[:5]:
        raw = f.read(speech.MAX_AUDIO_BYTES + 1)
        if len(raw) > speech.MAX_AUDIO_BYTES:
            return jsonify({"ok": False, "error": "Each voice sample must be under 2 MB."}), 413
        if raw:
            samples.append((raw, f.mimetype or "audio/webm"))
    try:
        identity = voice_identity.enroll_owner_voice(g.user, samples, challenge_token)
    except voice_identity.VoiceVerificationError as exc:
        return jsonify({"ok": False, "error": exc.message, "code": exc.code}), exc.status
    return jsonify({"ok": True, "identity": identity}), 201


@bp.post("/voice/verify")
def voice_verify():
    limited = _check_rate_limit(
        "voice_verify",
        current_app.config.get("VOICE_VERIFY_MAX_ATTEMPTS", 5),
        current_app.config.get("VOICE_VERIFY_WINDOW_SECONDS", 300),
    )
    if limited is not None:
        return limited
    file = request.files.get("audio")
    if not file:
        return jsonify({"ok": False, "error": "Attach an audio sample."}), 400
    raw = file.read(speech.MAX_AUDIO_BYTES + 1)
    if len(raw) > speech.MAX_AUDIO_BYTES:
        return jsonify({"ok": False, "error": "Audio sample must be under 2 MB."}), 413
    challenge_token = str(request.form.get("challenge_token") or "")
    try:
        res = voice_identity.verify_owner_voice(g.user, raw, file.mimetype or "audio/webm", challenge_token)
    except voice_identity.VoiceVerificationError as exc:
        return jsonify({"ok": False, "error": exc.message, "code": exc.code}), exc.status
    if res.get("verified"):
        session[VOICE_SESSION_VERIFIED_KEY] = time.time()
    else:
        session.pop(VOICE_SESSION_VERIFIED_KEY, None)
    return jsonify({"ok": True, **res}), 200


@bp.delete("/voice/identity")
def voice_delete():
    if g.user.role != "owner":
        return jsonify({"ok": False, "error": "Only the workspace owner can delete the voice identity."}), 403
    payload = request.get_json(silent=True) or {}
    if not _require_step_up(g.user, payload):
        return jsonify({"ok": False, "error": "Confirm your password (or MFA code) to delete your voice identity.", "code": "step_up_required"}), 403
    deleted = voice_identity.delete_owner_voice(g.user)
    session.pop(VOICE_SESSION_VERIFIED_KEY, None)
    return jsonify({"ok": True, "deleted": deleted}), 200


@bp.get("/voice-settings")
def voice_settings_page():
    pref = _get_or_create_prefs(g.user)
    return render_template(
        "assistant/voice_settings.html",
        pref=pref,
        speech=speech.speech_status(),
        voice_languages=[
            (code, voice_assistant.LANGUAGE_LABELS.get(code, code))
            for code in voice_assistant.SUPPORTED_LANGUAGES
        ],
        voice_status=voice_identity.verifier_status(g.user),
        ai_configured=ai_engine.llm_configured(),
        ai_provider=ai_engine.llm_provider(),
        ai_model=ai_engine.llm_model(),
        search_configured=ai_engine.search_configured(),
    )
