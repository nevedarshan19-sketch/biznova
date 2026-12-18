"""Request-scoped tenant and branch context plus workspace helpers."""
from contextvars import ContextVar

from sqlalchemy import select

from app.extensions import db
from app.models import Branch, Tenant
from app.services.errors import NotFoundError

_tenant_id: ContextVar[int] = ContextVar("biznova_tenant_id", default=1)
_branch_id: ContextVar[int] = ContextVar("biznova_branch_id", default=1)


def current_tenant_id() -> int:
    return int(_tenant_id.get())


def current_branch_id() -> int:
    return int(_branch_id.get())


def set_context(tenant_id: int | None = None, branch_id: int | None = None):
    token = (_tenant_id.set(int(tenant_id or 1)), _branch_id.set(int(branch_id or 1)))
    return token


def restore_context(token):
    _tenant_id.reset(token[0])
    _branch_id.reset(token[1])


def get_tenant(tenant_id: int | None = None) -> Tenant | None:
    return db.session.get(Tenant, tenant_id or current_tenant_id())


def default_branch(tenant_id: int | None = None) -> Branch | None:
    tenant_id = tenant_id or current_tenant_id()
    return db.session.scalar(
        select(Branch).where(Branch.tenant_id == tenant_id)
        .order_by(Branch.is_default.desc(), Branch.id.asc()).limit(1)
    )


def get_branch_or_404(branch_id: int, tenant_id: int | None = None) -> Branch:
    tenant_id = tenant_id or current_tenant_id()
    branch = db.session.scalar(select(Branch).where(Branch.tenant_id == tenant_id, Branch.id == branch_id))
    if branch is None:
        raise NotFoundError("Branch not found.")
    return branch


def uniq_slug(name: str) -> str:
    import re
    base = re.sub(r"[^a-z0-9]+", "-", (name or "workspace").lower()).strip("-")[:60] or "workspace"
    candidate, n = base, 2
    while db.session.scalar(select(Tenant.id).where(Tenant.slug == candidate)):
        candidate = f"{base[:52]}-{n}"
        n += 1
    return candidate
