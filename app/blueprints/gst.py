import json

from flask import Blueprint, Response, render_template, request

from app.blueprints.common import period_from_request
from app.blueprints.guards import feature_required
from app.services import gst_reports, reports
from app.services.permissions import permission_required

bp = Blueprint("gst", __name__, url_prefix="/gst")


def _data(tab, period):
    if tab == "gstr1":
        return gst_reports.gstr1_data(period.start, period.end)
    if tab == "gstr3b":
        return gst_reports.gstr3b_data(period.start, period.end)
    if tab == "notes":
        return gst_reports.notes_register(period.start, period.end)
    return None


@bp.get("")
@permission_required("gst.view")
@feature_required("gst")
def index():
    period = period_from_request()
    tab = request.args.get("tab", "gstr3b")
    if tab not in {"gstr1", "gstr3b", "notes"}:
        tab = "gstr3b"
    return render_template(
        "gst.html", tab=tab, period=period,
        gstr1=gst_reports.gstr1_data(period.start, period.end),
        gstr3b=gst_reports.gstr3b_data(period.start, period.end),
        notes=gst_reports.notes_register(period.start, period.end),
    )


@bp.get("/export/<kind>.json")
@permission_required("gst.export")
@feature_required("gst", allow_expired=True)
def export_json(kind):
    period = period_from_request()
    if kind == "gstr1":
        payload = gst_reports.gstr1_data(period.start, period.end)
    elif kind == "gstr3b":
        payload = gst_reports.gstr3b_data(period.start, period.end)
    elif kind == "notes":
        payload = gst_reports.notes_register(period.start, period.end)
    else:
        from flask import abort
        abort(404)
    body = json.dumps(payload, indent=2)
    return Response(body, content_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="biznova-{kind}-{period.start}-to-{period.end}.json"'
    })


@bp.get("/export/hsn.csv")
@permission_required("gst.export")
@feature_required("gst", allow_expired=True)
def export_hsn_csv():
    period = period_from_request()
    rows = gst_reports.gstr1_data(period.start, period.end)["hsn"]
    headers = ["HSN", "GST rate %", "UQC", "Quantity", "Taxable value (paise)", "CGST (paise)", "SGST (paise)", "IGST (paise)", "Total (paise)"]
    body = reports.csv_bytes(headers, [
        [row["hsn"], row["gst_rate"], row["uqc"], row["quantity"], row["taxable_value"], row["cgst"], row["sgst"], row["igst"], row["total_value"]]
        for row in rows
    ])
    return Response(body, content_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="biznova-hsn-{period.start}-to-{period.end}.csv"'
    })
