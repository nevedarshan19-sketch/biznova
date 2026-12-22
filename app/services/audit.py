import json

from app.extensions import db
from app.models import AuditEvent
from app.services import tenancy


def log_event(
    event_type: str,
    entity_type: str,
    entity_id: int | None,
    summary: str,
    *,
    details: dict | None = None,
    user_id: int | None = None,
) -> AuditEvent:
    ip_address = None
    try:
        from flask import has_request_context
        if has_request_context():
            from app.security import client_ip
            ip_address = client_ip()[:64] or None
    except Exception:
        pass
    event = AuditEvent(
        tenant_id=tenancy.current_tenant_id(),
        branch_id=tenancy.current_branch_id(),
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=summary[:300],
        details_json=json.dumps(details, default=str) if details else None,
        user_id=user_id,
        ip_address=ip_address,
    )
    db.session.add(event)
    return event
