"""Authenticated JSON endpoints for the read-only AI business assistant."""
import json

from flask import Blueprint, current_app, g, jsonify, request

from app.security import client_ip, rate_limit_message, reserve_attempt
from app.services import assistant
from app.services.permissions import has_permission

bp = Blueprint("assistant", __name__, url_prefix="/assistant")


@bp.before_request
def guard_json_access():
    user = getattr(g, "user", None)
    if not user:
        return jsonify({"ok": False, "error": "Sign in to use the assistant.", "code": "unauthenticated"}), 401
    if not has_permission("assistant.view", user):
        return jsonify(
            {"ok": False, "error": "Your role does not allow using the assistant.", "code": "forbidden"}
        ), 403
    return None


@bp.get("/status")
def status():
    payload = assistant.status_payload()
    payload["ok"] = True
    return jsonify(payload), 200


@bp.post("/chat")
def chat():
    if not assistant.assistant_enabled():
        return jsonify(
            {
                "ok": False,
                "error": "The AI assistant is disabled on this server.",
                "code": "disabled",
            }
        ), 503

    limit = max(1, int(current_app.config.get("ASSISTANT_RATE_LIMIT", 30) or 30))
    window = max(1, int(current_app.config.get("ASSISTANT_RATE_WINDOW_SECONDS", 60) or 60))
    decision = reserve_attempt(
        f"assistant:{getattr(g.user, 'id', 'anon')}:{client_ip()}",
        limit=limit,
        window=window,
    )
    if not decision.allowed:
        retry_after = max(1, int(decision.retry_after or 1))
        response = jsonify(
            {
                "ok": False,
                "error": rate_limit_message("Too many assistant requests.", retry_after),
                "code": "rate_limited",
                "retry_after": retry_after,
            }
        )
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(
            {"ok": False, "error": "Send a JSON body with a 'message' field.", "code": "invalid_request"}
        ), 400
    message = payload.get("message")
    if not isinstance(message, str):
        return jsonify({"ok": False, "error": "Message must be text.", "code": "invalid_request"}), 400
    message = message.strip()
    if not message:
        return jsonify({"ok": False, "error": "Type or say a question first.", "code": "empty_message"}), 400
    if len(message) > assistant.MAX_MESSAGE_CHARS:
        return jsonify(
            {
                "ok": False,
                "error": f"Please keep each question under {assistant.MAX_MESSAGE_CHARS} characters.",
                "code": "message_too_long",
            }
        ), 400

    try:
        result = assistant.answer_question(message)
    except assistant.AssistantDisabledError:
        return jsonify(
            {"ok": False, "error": "The AI assistant is disabled on this server.", "code": "disabled"}
        ), 503
    except assistant.AssistantProviderError:
        return jsonify(
            {
                "ok": False,
                "error": assistant.PROVIDER_ERROR_MESSAGE,
                "code": "provider_unavailable",
            }
        ), 502
    except Exception as exc:  # pragma: no cover - defensive safety net
        current_app.logger.error(
            json.dumps({"event": "assistant_failed", "type": type(exc).__name__, "user_id": getattr(g.user, "id", None)})
        )
        return jsonify(
            {
                "ok": False,
                "error": "The assistant couldn't complete that request. Please try again.",
                "code": "assistant_error",
            }
        ), 500

    # Log only routing metadata — never the question text, transcript or audio.
    current_app.logger.info(
        json.dumps(
            {
                "event": "assistant_query",
                "user_id": getattr(g.user, "id", None),
                "intent": result.get("intent"),
                "source": result.get("source"),
                "chars": len(message),
            }
        )
    )
    return jsonify(
        {
            "ok": True,
            **result,
            "configured": assistant.provider_configured(),
            "quick_questions": list(assistant.QUICK_QUESTIONS),
        }
    ), 200
