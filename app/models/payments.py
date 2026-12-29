"""Payments, verified webhook events and refunds (provider-agnostic)."""
from app.extensions import db
from app.models.base import TimestampMixin, utcnow

PAYMENT_CREATED = "created"
PAYMENT_PENDING = "pending"
PAYMENT_CAPTURED = "captured"
PAYMENT_FAILED = "failed"
PAYMENT_REFUNDED = "refunded"
PAYMENT_PARTIALLY_REFUNDED = "partially_refunded"
PAYMENT_STATUSES = (
    PAYMENT_CREATED, PAYMENT_PENDING, PAYMENT_CAPTURED,
    PAYMENT_FAILED, PAYMENT_REFUNDED, PAYMENT_PARTIALLY_REFUNDED,
)

# Recorded payment methods used by the cash/UPI collection workflows.
PAYMENT_METHOD_CASH = "CASH"
PAYMENT_METHOD_UPI = "UPI"
PAYMENT_METHODS = (PAYMENT_METHOD_CASH, PAYMENT_METHOD_UPI)

REFUND_REQUESTED = "requested"
REFUND_PROCESSED = "processed"
REFUND_FAILED = "failed"
MANUAL_REFUND_RECORDED = "recorded_manually"


class PaymentConfig(TimestampMixin, db.Model):
    """Per-tenant payment provider configuration; secrets are Fernet-encrypted."""

    __tablename__ = "payment_configs"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, unique=True, index=True)
    provider = db.Column(db.String(24), nullable=False, default="razorpay")
    key_id = db.Column(db.String(80), nullable=True)
    key_secret_encrypted = db.Column(db.Text, nullable=True)
    webhook_secret_encrypted = db.Column(db.Text, nullable=True)
    upi_vpa = db.Column(db.String(120), nullable=True)
    payee_name = db.Column(db.String(120), nullable=True)
    is_enabled = db.Column(db.Boolean, nullable=False, default=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("provider IN ('razorpay','manual')", name="ck_payment_configs_provider"),
    )


class Payment(TimestampMixin, db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True)
    branch_id = db.Column(db.Integer, db.ForeignKey("branches.id"), nullable=False, index=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="RESTRICT"), nullable=False, index=True)
    provider = db.Column(db.String(24), nullable=False, default="razorpay")
    idempotency_key = db.Column(db.String(80), nullable=False)
    provider_order_id = db.Column(db.String(120), nullable=True, index=True)
    provider_payment_id = db.Column(db.String(120), nullable=True, index=True)
    provider_qr_id = db.Column(db.String(120), nullable=True)
    amount_paise = db.Column(db.Integer, nullable=False)
    amount_refunded_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    currency = db.Column(db.String(3), nullable=False, default="INR")
    status = db.Column(db.String(24), nullable=False, default=PAYMENT_CREATED, index=True)
    method = db.Column(db.String(24), nullable=True)
    vpa = db.Column(db.String(120), nullable=True)
    utr = db.Column(db.String(64), nullable=True, index=True)
    provider_txn_id = db.Column(db.String(120), nullable=True)
    failure_reason = db.Column(db.String(300), nullable=True)
    upi_uri = db.Column(db.Text, nullable=True)
    qr_image_url = db.Column(db.Text, nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    sale = db.relationship("Sale", back_populates="payments")
    refunds = db.relationship("Refund", back_populates="payment", lazy="selectin")

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "idempotency_key", name="uq_payments_tenant_idempotency"),
        db.UniqueConstraint("provider", "provider_order_id", name="uq_payments_provider_order"),
        db.UniqueConstraint("provider", "provider_payment_id", name="uq_payments_provider_payment"),
        db.CheckConstraint("amount_paise > 0 AND amount_paise <= 1000000000000000", name="ck_payments_amount"),
        db.CheckConstraint("status IN ('created','pending','captured','failed','refunded','partially_refunded')", name="ck_payments_status"),
    )


class PaymentWebhookEvent(TimestampMixin, db.Model):
    """Idempotency ledger of verified provider webhook events."""

    __tablename__ = "payment_webhook_events"

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(24), nullable=False)
    event_id = db.Column(db.String(160), nullable=False)
    event_type = db.Column(db.String(80), nullable=False)
    tenant_id = db.Column(db.Integer, nullable=True, index=True)
    payload_sha256 = db.Column(db.String(64), nullable=False)
    processed_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    outcome = db.Column(db.String(80), nullable=False, default="processed")

    __table_args__ = (
        db.UniqueConstraint("provider", "event_id", name="uq_webhook_provider_event"),
    )


class Refund(TimestampMixin, db.Model):
    __tablename__ = "refunds"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, index=True)
    sales_return_id = db.Column(db.Integer, db.ForeignKey("sales_returns.id", ondelete="SET NULL"), nullable=True, index=True)
    provider = db.Column(db.String(24), nullable=False, default="razorpay")
    provider_refund_id = db.Column(db.String(120), nullable=True, index=True)
    idempotency_key = db.Column(db.String(80), nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(300), nullable=False)
    status = db.Column(db.String(24), nullable=False, default=REFUND_REQUESTED)
    method = db.Column(db.String(24), nullable=True)
    manual_reference = db.Column(db.String(120), nullable=True)
    applied_at = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    payment = db.relationship("Payment", back_populates="refunds")
    sales_return = db.relationship("SalesReturn", back_populates="refunds")

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "idempotency_key", name="uq_refunds_tenant_idempotency"),
        db.UniqueConstraint("provider", "provider_refund_id", name="uq_refunds_provider_refund"),
        db.CheckConstraint("amount_paise > 0 AND amount_paise <= 1000000000000000", name="ck_refunds_amount"),
        db.CheckConstraint("status IN ('requested','processed','failed','recorded_manually')", name="ck_refunds_status"),
    )
