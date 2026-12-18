from app.extensions import db
from app.models.base import utcnow


class AuditEvent(db.Model):
    __tablename__ = "audit_events"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=True, index=True)
    event_type = db.Column(db.String(60), nullable=False, index=True)
    entity_type = db.Column(db.String(32), nullable=False, index=True)
    entity_id = db.Column(db.Integer, nullable=True, index=True)
    summary = db.Column(db.String(300), nullable=False)
    details_json = db.Column(db.Text, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class IdempotencyRecord(db.Model):
    """Persistent tenant-scoped idempotency key. Unique constraint makes retries safe."""

    __tablename__ = "idempotency_records"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    key = db.Column(db.String(80), nullable=False, index=True)
    scope = db.Column(db.String(40), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    response_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "key", name="uq_idempotency_tenant_key"),
    )


class LoginAttempt(db.Model):
    """Sliding-window login/security attempt ledger shared across processes."""

    __tablename__ = "login_attempts"

    id = db.Column(db.Integer, primary_key=True)
    bucket_key = db.Column(db.String(160), nullable=False, index=True)
    attempted_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class TallyLedgerMapping(db.Model):
    __tablename__ = "tally_ledger_mappings"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True)
    mapping_type = db.Column(db.String(32), nullable=False)
    source_name = db.Column(db.String(120), nullable=False)
    tally_name = db.Column(db.String(120), nullable=False)
    tally_group = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "mapping_type", "source_name", name="uq_tally_mapping_scope"),
    )


class TallyExport(db.Model):
    __tablename__ = "tally_exports"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True)
    kind = db.Column(db.String(40), nullable=False)
    export_format = db.Column(db.String(12), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    row_count = db.Column(db.Integer, nullable=False, default=0)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        db.Index("ix_tally_exports_tenant_period", "tenant_id", "start_date", "end_date"),
    )
