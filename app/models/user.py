from werkzeug.security import check_password_hash, generate_password_hash
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.extensions import db
from app.models.base import TimestampMixin

ROLE_OWNER = "owner"
ROLE_MANAGER = "manager"
ROLE_ACCOUNTANT = "accountant"
ROLE_CASHIER = "cashier"
ROLE_INVENTORY_MANAGER = "inventory_manager"

ROLES = (
    ROLE_OWNER,
    ROLE_MANAGER,
    ROLE_ACCOUNTANT,
    ROLE_CASHIER,
    ROLE_INVENTORY_MANAGER,
)
ROLE_LABELS = {
    ROLE_OWNER: "Owner",
    ROLE_MANAGER: "Manager",
    ROLE_ACCOUNTANT: "Accountant",
    ROLE_CASHIER: "Cashier",
    ROLE_INVENTORY_MANAGER: "Inventory manager",
}

_hasher = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)


class User(TimestampMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=True, index=True)
    username = db.Column(db.String(80), nullable=False, unique=True, index=True)
    display_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(24), nullable=False, default=ROLE_OWNER, server_default=ROLE_OWNER)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    mfa_enabled = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    mfa_secret_encrypted = db.Column(db.Text, nullable=True)
    recovery_codes_hash = db.Column(db.Text, nullable=True)
    last_login_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.CheckConstraint(
            "role IN ('owner','manager','accountant','cashier','inventory_manager')",
            name="ck_users_role",
        ),
    )

    def set_password(self, password: str) -> None:
        self.password_hash = _hasher.hash(password)

    def check_password(self, password: str) -> bool:
        if not self.password_hash:
            return False
        if self.password_hash.startswith("$argon2"):
            try:
                return _hasher.verify(self.password_hash, password)
            except (VerificationError, VerifyMismatchError, InvalidHashError):
                return False
        return check_password_hash(self.password_hash, password)

    def needs_rehash(self) -> bool:
        if not self.password_hash:
            return True
        if not self.password_hash.startswith("$argon2"):
            return True
        try:
            return _hasher.check_needs_rehash(self.password_hash)
        except InvalidHashError:
            return True

    def upgrade_password_hash(self, password: str) -> None:
        """Upgrade a legacy Werkzeug hash after a successful sign-in."""
        self.password_hash = _hasher.hash(password)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"<User {self.username}>"
