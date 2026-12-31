"""Workspace onboarding, staff accounts, roles and branches."""
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    AuditEvent, Branch, BusinessSettings, Tenant, User, ROLES, ROLE_LABELS,
    ROLE_OWNER, ROLE_MANAGER, ROLE_ACCOUNTANT, ROLE_CASHIER, ROLE_INVENTORY_MANAGER, utcnow,
)
from app.services import audit, business_types, commercial, gst, tenancy
from app.services.errors import ConflictError, ForbiddenError, FormValidator, NotFoundError, ValidationError
from app.services.permissions import has_permission
from app.services.transactions import atomic_write, fresh_entity

ASSIGNABLE_ROLES = (ROLE_MANAGER, ROLE_ACCOUNTANT, ROLE_CASHIER, ROLE_INVENTORY_MANAGER)
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,39}$")


def strong_password(password: str) -> bool:
    return (
        12 <= len(password) <= 128
        and any(c.islower() for c in password)
        and any(c.isupper() for c in password)
        and any(c.isdigit() for c in password)
        and any(not c.isalnum() and not c.isspace() for c in password)
    )


@atomic_write
def register_workspace(form) -> User:
    """Create an independent tenant, default branch, settings and owner login."""
    validator = FormValidator(form)
    business_name = validator.text("business_name", "Business name", required=True, max_len=120)
    username = validator.text("username", "Username", required=True, max_len=40).lower()
    display_name = validator.text("display_name", "Your name", required=True, max_len=120)
    state_code = validator.text("state_code", "State code", required=False, max_len=2, default="27") or "27"
    business_type = str(form.get("business_type", "") or "").strip() or "general"
    if not business_types.valid(business_type):
        validator.errors["business_type"] = "Choose a valid business type."
    password = form.get("password", "")
    if not USERNAME_RE.fullmatch(username):
        validator.errors["username"] = "Use 3–40 lowercase letters, digits, dots, underscores or dashes."
    if not strong_password(password) or password != form.get("confirm_password"):
        validator.errors["password"] = "Use 12–128 characters with upper, lower, digit and symbol, and confirm it."
    if not gst.valid_state_code(state_code):
        validator.errors["state_code"] = "Choose a valid two-digit GST state code."
    if db.session.scalar(select(User.id).where(User.username == username)):
        validator.errors["username"] = "That username is already taken."
    validator.raise_if_errors()
    # The trial starts once, at workspace registration, and never resets for new
    # users or future logins. Duration is capped at 60 days by the service.
    now = utcnow()
    trial_ends_at = now + timedelta(days=commercial.get_trial_days())
    tenant = Tenant(
        name=business_name, slug=tenancy.uniq_slug(business_name),
        business_type=business_type, trial_started_at=now, trial_ends_at=trial_ends_at,
        trial_extended_days=0, is_grandfathered=False,
    )
    db.session.add(tenant)
    db.session.flush()
    branch = Branch(
        tenant_id=tenant.id, name="Main branch", code="MAIN", state_code=state_code,
        is_default=True,
    )
    db.session.add(branch)
    db.session.flush()
    settings = BusinessSettings(
        tenant_id=tenant.id, business_name=business_name, currency="INR",
        timezone="Asia/Kolkata", theme="light", state_code=state_code,
        category=business_types.category_for(business_type),
    )
    db.session.add(settings)
    owner = User(
        tenant_id=tenant.id, branch_id=branch.id, username=username,
        display_name=display_name, role=ROLE_OWNER,
    )
    owner.set_password(password)
    db.session.add(owner)
    db.session.flush()
    token = tenancy.set_context(tenant.id, branch.id)
    try:
        audit.log_event(
            "workspace.created", "tenant", tenant.id,
            f"Created workspace {business_name}",
            details={
                "slug": tenant.slug, "business_type": business_type,
                "trial_started_at": now.isoformat(), "trial_ends_at": trial_ends_at.isoformat(),
            },
            user_id=owner.id,
        )
    finally:
        tenancy.restore_context(token)
    db.session.commit()
    return owner


@atomic_write
def create_employee(form, actor):
    if not has_permission("team.manage", actor):
        raise ForbiddenError("Your role does not allow managing team members.")
    commercial.assert_can_add_user(actor.tenant_id)
    validator = FormValidator(form)
    username = validator.text("username", "Username", required=True, max_len=40).lower()
    display_name = validator.text("display_name", "Display name", required=True, max_len=120)
    role = validator.choice("role", "Role", ASSIGNABLE_ROLES)
    branch_raw = validator.text("branch_id", "Branch", required=False, max_len=12).strip()
    password = form.get("password", "")
    if not USERNAME_RE.fullmatch(username):
        validator.errors["username"] = "Use 3–40 lowercase letters, digits, dots, underscores or dashes."
    if not strong_password(password):
        validator.errors["password"] = "Use 12–128 chars with upper, lower, digit and symbol."
    if db.session.scalar(select(User.id).where(User.username == username)):
        validator.errors["username"] = "That username is already taken."
    branch = None
    if branch_raw:
        try:
            branch = tenancy.get_branch_or_404(int(branch_raw), actor.tenant_id)
        except (ValueError, NotFoundError):
            validator.errors["branch_id"] = "Choose a valid branch in this workspace."
    validator.raise_if_errors()
    user = User(
        tenant_id=actor.tenant_id, branch_id=branch.id if branch else None,
        username=username, display_name=display_name, role=role, is_active=True,
    )
    user.set_password(password)
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise ValidationError("That username is already taken.", {"username": "Choose another username."})
    audit.log_event(
        "team.created", "user", user.id,
        f"Created {role} account {username}",
        details={"role": role, "branch_id": user.branch_id}, user_id=actor.id,
    )
    db.session.commit()
    return user


@atomic_write
def update_employee(user_id: int, form, actor: User) -> User:
    if not has_permission("team.manage", actor):
        raise ForbiddenError("Your role does not allow managing team members.")
    employee = db.session.get(User, user_id)
    if employee is None or employee.tenant_id != actor.tenant_id:
        raise NotFoundError("Employee not found.")
    if employee.id == actor.id:
        raise ConflictError("You cannot change your own role or active status.")
    validator = FormValidator(form)
    role = validator.choice("role", "Role", ASSIGNABLE_ROLES)
    branch_raw = validator.text("branch_id", "Branch", required=False, max_len=12).strip()
    branch = None
    if branch_raw:
        try:
            branch = tenancy.get_branch_or_404(int(branch_raw), actor.tenant_id)
        except (ValueError, NotFoundError):
            validator.errors["branch_id"] = "Choose a valid branch in this workspace."
    validator.raise_if_errors()
    before = {"role": employee.role, "branch_id": employee.branch_id}
    employee.role = role
    employee.branch_id = branch.id if branch else None
    audit.log_event(
        "team.updated", "user", employee.id, f"Updated employee {employee.username}",
        details={"before": before, "after": {"role": role, "branch_id": employee.branch_id}},
        user_id=actor.id,
    )
    db.session.commit()
    return employee


@atomic_write
def set_employee_active(user_id: int, active: bool, actor: User) -> User:
    if not has_permission("team.manage", actor):
        raise ForbiddenError("Your role does not allow managing team members.")
    employee = db.session.get(User, user_id)
    if employee is None or employee.tenant_id != actor.tenant_id:
        raise NotFoundError("Employee not found.")
    if employee.id == actor.id:
        raise ConflictError("You cannot deactivate your own account.")
    if employee.role == ROLE_OWNER:
        raise ConflictError("The workspace owner cannot be deactivated here.")
    if employee.is_active == active:
        raise ConflictError("Employee is already in that state.")
    employee.is_active = active
    audit.log_event(
        "team.activated" if active else "team.deactivated", "user", employee.id,
        f"{'Activated' if active else 'Deactivated'} employee {employee.username}", user_id=actor.id,
    )
    db.session.commit()
    return employee


def employees(tenant_id: int) -> list[User]:
    return db.session.scalars(
        select(User).where(User.tenant_id == tenant_id).order_by(User.id)
    ).all()


@atomic_write
def create_branch(form, actor: User) -> Branch:
    if not has_permission("branches.manage", actor):
        raise ForbiddenError("Your role does not allow managing branches.")
    commercial.assert_can_add_branch(actor.tenant_id)
    validator = FormValidator(form)
    name = validator.text("name", "Branch name", required=True, max_len=120)
    code = validator.text("code", "Branch code", required=True, max_len=24).upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,23}", code or ""):
        validator.errors["code"] = "Use 2–24 uppercase letters, digits, dashes or underscores."
    state_code = validator.text("state_code", "State code", required=False, max_len=2, default="27") or "27"
    if not gst.valid_state_code(state_code):
        validator.errors["state_code"] = "Choose a valid two-digit GST state code."
    address = validator.text("address", "Address", required=False, max_len=300)
    phone = validator.text("phone", "Phone", required=False, max_len=30)
    duplicate = db.session.scalar(select(Branch.id).where(
        Branch.tenant_id == actor.tenant_id, Branch.code == code
    ))
    if duplicate:
        validator.errors["code"] = "That branch code already exists."
    validator.raise_if_errors()
    existing = db.session.scalar(select(Branch.id).where(Branch.tenant_id == actor.tenant_id))
    branch = Branch(
        tenant_id=actor.tenant_id, name=name, code=code, state_code=state_code,
        address=address or None, phone=phone or None,
        is_default=existing is None,
    )
    db.session.add(branch)
    db.session.flush()
    audit.log_event(
        "branch.created", "branch", branch.id, f"Created branch {name}",
        details={"code": code, "state_code": state_code}, user_id=actor.id,
    )
    db.session.commit()
    return branch


@atomic_write
def set_default_branch(branch_id: int, actor: User) -> Branch:
    if not has_permission("branches.manage", actor):
        raise ForbiddenError("Your role does not allow managing branches.")
    branch = tenancy.get_branch_or_404(branch_id, actor.tenant_id)
    current = db.session.scalars(select(Branch).where(Branch.tenant_id == actor.tenant_id)).all()
    for item in current:
        item.is_default = item.id == branch.id
    audit.log_event(
        "branch.default", "branch", branch.id, f"Made {branch.name} the default branch",
        user_id=actor.id,
    )
    db.session.commit()
    return branch


@atomic_write
def set_branch_active(branch_id: int, active: bool, actor: User) -> Branch:
    if not has_permission("branches.manage", actor):
        raise ForbiddenError("Your role does not allow managing branches.")
    branch = tenancy.get_branch_or_404(branch_id, actor.tenant_id)
    if branch.is_active == active:
        raise ConflictError("Branch is already in that state.")
    if not active:
        if branch.is_default:
            raise ConflictError("Choose another default branch before deactivating this one.")
        count = db.session.scalar(
            select(db.func.count(Branch.id)).where(
                Branch.tenant_id == actor.tenant_id, Branch.is_active.is_(True)
            )
        )
        if count <= 1:
            raise ConflictError("A workspace must keep at least one active branch.")
    branch.is_active = active
    audit.log_event(
        "branch.activated" if active else "branch.deactivated", "branch", branch.id,
        f"{'Activated' if active else 'Deactivated'} branch {branch.name}", user_id=actor.id,
    )
    db.session.commit()
    return branch
