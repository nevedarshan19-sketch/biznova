import secrets
from datetime import date

from flask import Blueprint, Response, flash, g, redirect, render_template, request
from sqlalchemy import select

from app.blueprints.guards import feature_required
from app.extensions import db
from app.models import BusinessSettings
from app.services import gst_reports, tally, tenancy
from app.services.clock import business_today
from app.services.errors import ServiceError
from app.services.permissions import permission_required

bp = Blueprint("tally", __name__, url_prefix="/tally")


def _parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _default_period():
    settings = BusinessSettings.get(tenancy.current_tenant_id())
    today = business_today(settings.timezone)
    return today.replace(day=1), today


@bp.get("")
@permission_required("tally.view")
@feature_required("tally")
def index():
    default_start, default_end = _default_period()
    start = _parse_day(request.args.get("from")) or default_start
    end = _parse_day(request.args.get("to")) or default_end
    kind = request.args.get("kind", "sales")
    if kind not in tally.EXPORT_KINDS:
        kind = "sales"
    preview = None
    error = None
    if start > end:
        error = "Start date must be on or before end date."
    else:
        try:
            preview = tally.preview(kind, start, end)
        except ServiceError as exc:
            error = exc.message
    return render_template(
        "tally.html", kinds=tally.EXPORT_KINDS, kind=kind, start=start, end=end,
        preview=preview, error=error, history=tally.export_history(),
        mappings=tally.mapping_rows(), mapping_types=tally.MAPPING_TYPES,
    )


@bp.post("/export")
@permission_required("tally.export")
@feature_required("tally", allow_expired=True)
def export():
    kind = request.form.get("kind", "")
    fmt = request.form.get("format", "xml")
    start = _parse_day(request.form.get("from"))
    end = _parse_day(request.form.get("to"))
    if not start or not end:
        flash("Choose valid start and end dates.", "error")
        return redirect("/tally", code=303)
    try:
        result = tally.export_tally(kind, fmt, start, end, g.user)
    except ServiceError as exc:
        flash(exc.message, "error")
        return redirect(f"/tally?kind={kind}&from={start}&to={end}", code=303)
    flash(
        ("Duplicate export detected: identical content was already exported" + (f" as export #{result['duplicate_of']}." if result['duplicate_of'] else ".") if result["duplicate"] else "Export generated.")
        + (f" {len(result['warnings'])} validation warning(s)." if result["warnings"] else ""),
        "info" if result["duplicate"] or result["warnings"] else "success",
    )
    response = Response(result["content"], mimetype=result["mimetype"])
    response.headers["Content-Disposition"] = f'attachment; filename="{result["filename"]}"'
    response.headers["X-Biznova-Export-Id"] = str(result["export_id"])
    response.headers["X-Biznova-Sha256"] = result["sha256"]
    response.headers["X-Biznova-Duplicate"] = "true" if result["duplicate"] else "false"
    return response


@bp.post("/mappings")
@permission_required("tally.export")
@feature_required("tally")
def save_mapping():
    try:
        tally.save_mapping(request.form, g.user)
        flash("Mapping saved.", "success")
    except ServiceError as exc:
        flash(exc.message, "error")
    return redirect("/tally#mappings", code=303)


@bp.post("/mappings/<int(min=1,max=2147483647):mapping_id>/delete")
@permission_required("tally.export")
@feature_required("tally")
def delete_mapping(mapping_id):
    try:
        tally.delete_mapping(mapping_id, g.user)
        flash("Mapping removed.", "success")
    except ServiceError as exc:
        flash(exc.message, "error")
    return redirect("/tally#mappings", code=303)
