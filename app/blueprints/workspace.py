from flask import Blueprint, flash, g, redirect, render_template, request, session
from sqlalchemy import select

from app.blueprints.common import attempt
from app.extensions import db
from app.models import Branch, User, ROLE_LABELS
from app.security import safe_referrer_path
from app.services import team, tenancy
from app.services.errors import ConflictError, NotFoundError
from app.services.permissions import permission_required

bp = Blueprint("workspace", __name__)


@bp.get("/team")
@permission_required("team.view")
def team_index():
    tenant_id = tenancy.current_tenant_id()
    employees = team.employees(tenant_id)
    branches = db.session.scalars(
        select(Branch).where(Branch.tenant_id == tenant_id).order_by(Branch.name)
    ).all()
    return render_template(
        "workspace/team.html", employees=employees, branches=branches,
        roles=[r for r in team.ASSIGNABLE_ROLES], role_labels=ROLE_LABELS,
    )


@bp.post("/team/new")
@permission_required("team.manage")
def team_create():
    result, errors, status = attempt(lambda: team.create_employee(request.form, g.user))
    if errors:
        tenant_id = tenancy.current_tenant_id()
        return render_template(
            "workspace/team.html", employees=team.employees(tenant_id),
            branches=db.session.scalars(select(Branch).where(Branch.tenant_id == tenant_id)).all(),
            roles=team.ASSIGNABLE_ROLES, role_labels=ROLE_LABELS,
            errors=errors, form=request.form,
        ), status
    flash(f"Employee {result.username} created.", "success")
    return redirect("/team", code=303)


@bp.post("/team/<int(min=1,max=2147483647):user_id>/update")
@permission_required("team.manage")
def team_update(user_id):
    _, errors, status = attempt(lambda: team.update_employee(user_id, request.form, g.user))
    if errors:
        flash(errors.get("_form", "Could not update employee."), "error")
        return redirect("/team", code=303)
    flash("Employee updated.", "success")
    return redirect("/team", code=303)


@bp.post("/team/<int(min=1,max=2147483647):user_id>/toggle")
@permission_required("team.manage")
def team_toggle(user_id):
    active = request.form.get("active") == "1"
    _, errors, status = attempt(lambda: team.set_employee_active(user_id, active, g.user))
    if errors:
        flash(errors.get("_form", "Could not update employee."), "error")
    else:
        flash("Employee status updated.", "success")
    return redirect("/team", code=303)


@bp.get("/branches")
@permission_required("branches.view")
def branches_index():
    tenant_id = tenancy.current_tenant_id()
    branches = db.session.scalars(
        select(Branch).where(Branch.tenant_id == tenant_id).order_by(Branch.is_default.desc(), Branch.name)
    ).all()
    return render_template("workspace/branches.html", branches=branches)


@bp.post("/branches/new")
@permission_required("branches.manage")
def branch_create():
    result, errors, status = attempt(lambda: team.create_branch(request.form, g.user))
    if errors:
        tenant_id = tenancy.current_tenant_id()
        return render_template(
            "workspace/branches.html",
            branches=db.session.scalars(select(Branch).where(Branch.tenant_id == tenant_id)).all(),
            errors=errors, form=request.form,
        ), status
    flash(f"Branch {result.name} created.", "success")
    return redirect("/branches", code=303)


@bp.post("/branches/<int(min=1,max=2147483647):branch_id>/default")
@permission_required("branches.manage")
def branch_default(branch_id):
    _, errors, status = attempt(lambda: team.set_default_branch(branch_id, g.user))
    if errors:
        flash(errors.get("_form", "Could not update branch."), "error")
    else:
        flash("Default branch updated.", "success")
    return redirect("/branches", code=303)


@bp.post("/branches/<int(min=1,max=2147483647):branch_id>/toggle")
@permission_required("branches.manage")
def branch_toggle(branch_id):
    active = request.form.get("active") == "1"
    _, errors, status = attempt(lambda: team.set_branch_active(branch_id, active, g.user))
    if errors:
        flash(errors.get("_form", "Could not update branch."), "error")
    else:
        flash("Branch status updated.", "success")
    return redirect("/branches", code=303)


@bp.post("/branch/select")
def branch_select():
    if not getattr(g, "user", None):
        return redirect("/auth/login")
    target = safe_referrer_path("/")
    try:
        branch_id = int(request.form.get("branch_id", "0"))
    except ValueError:
        branch_id = 0
    try:
        branch = tenancy.get_branch_or_404(branch_id, g.user.tenant_id)
    except NotFoundError:
        flash("Choose a valid branch in your workspace.", "error")
        return redirect(target, code=303)
    if not branch.is_active:
        flash("That branch is inactive.", "error")
        return redirect(target, code=303)
    if g.user.role != "owner" and g.user.branch_id and g.user.branch_id != branch.id:
        flash("Your account is assigned to a different branch.", "error")
        return redirect(target, code=303)
    session["branch_id"] = branch.id
    tenancy.set_context(g.user.tenant_id, branch.id)
    return redirect(target, code=303)
