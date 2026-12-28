from app.extensions import db
from app.models.base import utcnow


SHOP_CATEGORIES = (
    "Grocery & General Store",
    "Clothing & Apparel",
    "Electronics & Mobiles",
    "Pharmacy & Wellness",
    "Hardware & Tools",
    "Stationery & Books",
    "Cafe & Bakery",
    "Salon & Beauty",
    "Jewellery & Gifts",
    "Home & Furniture",
    "Automobile & Spares",
    "Wholesale & Distribution",
    "Services & Other",
)

DASHBOARD_LAYOUTS = ("showcase", "balanced", "compact")


class BusinessSettings(db.Model):
    """Per-tenant business profile and display preferences."""

    __tablename__ = "business_settings"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(
        db.Integer, nullable=False, unique=True, index=True,
        default=1, server_default="1",
    )
    business_name = db.Column(db.String(120), nullable=False, default="BizNova")
    currency = db.Column(db.String(3), nullable=False, default="INR")
    timezone = db.Column(db.String(64), nullable=False, default="Asia/Kolkata")
    theme = db.Column(db.String(10), nullable=False, default="light", server_default="light")
    gstin = db.Column(db.String(15), nullable=True)
    state_code = db.Column(db.String(2), nullable=False, default="27", server_default="27")
    address = db.Column(db.String(300), nullable=True)
    phone = db.Column(db.String(30), nullable=True)
    invoice_prefix = db.Column(db.String(8), nullable=False, default="INV", server_default="INV")
    category = db.Column(db.String(60), nullable=True)
    dashboard_layout = db.Column(db.String(24), nullable=False, default="showcase", server_default="showcase")
    onboarding_completed_at = db.Column(db.DateTime, nullable=True)
    onboarding_skipped_at = db.Column(db.DateTime, nullable=True)
    cash_balance_paise = db.Column(db.BigInteger, nullable=True)
    bank_balance_paise = db.Column(db.BigInteger, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("theme IN ('light', 'dark', 'system')", name="ck_settings_theme"),
        db.CheckConstraint("length(currency) = 3", name="ck_settings_currency"),
        db.CheckConstraint("length(state_code) = 2", name="ck_settings_state_code"),
        db.CheckConstraint(
            "dashboard_layout IN ('showcase', 'balanced', 'compact')",
            name="ck_settings_dashboard_layout",
        ),
    )

    @classmethod
    def get(cls, tenant_id: int | None = None) -> "BusinessSettings":
        """Read settings for a tenant without inserting or flushing rows on GET."""
        if tenant_id is None:
            from app.services.tenancy import current_tenant_id
            tenant_id = current_tenant_id()
        with db.session.no_autoflush:
            settings = db.session.scalar(db.select(cls).where(cls.tenant_id == tenant_id))
        if settings is None:
            settings = cls(
                id=1,
                tenant_id=tenant_id,
                business_name="BizNova",
                currency="INR",
                timezone="Asia/Kolkata",
                theme="light",
                state_code="27",
                invoice_prefix="INV",
                dashboard_layout="showcase",
            )
        return settings
