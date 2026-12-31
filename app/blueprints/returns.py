import secrets

from flask import Blueprint, flash, g, redirect, render_template, request

from app.blueprints.guards import active_required, feature_required
from app.models import Payment, Sale, SalesReturn
from app.services import payments as payment_service
from app.services import returns, tenancy
from app.services.clock import business_today
from app.services.errors import ServiceError
from app.services.permissions import permission_required

bp = Blueprint("returns", __name__, url_prefix="/returns")


@bp.get("")
@permission_required("returns.view")
@feature_required("returns")
def index():
    return render_template("returns/list.html", returns=returns.list_returns())


@bp.route("/sales/<int(min=1,max=2147483647):sale_id>/new", methods=["GET", "POST"])
@permission_required("returns.manage")
@feature_required("returns")
@active_required
def create(sale_id):
    sale = payment_service.get_sale_for_tenant(sale_id)
    errors, status = {}, 200
    if request.method == "POST":
        key = request.form.get("idempotency_key") or secrets.token_urlsafe(24)
        try:
            row, created = returns.create_return(sale_id, request.form, g.user, key)
        except ServiceError as exc:
            errors = {"_form": exc.message, **exc.field_errors}
            status = exc.status_code
        else:
            flash("Sales return recorded, stock restored and GST credit note generated." if created else "This return was already recorded.", "success")
            return redirect(f"/returns/{row.id}", code=303)
        form = request.form
    else:
        form = {"business_date": business_today(g.business.timezone).isoformat()}
    return render_template(
        "returns/form.html", sale=sale, lines=returns.returnable_lines(sale),
        form=form, errors=errors, idempotency_key=secrets.token_urlsafe(24),
    ), status


@bp.get("/<int(min=1,max=2147483647):return_id>")
@permission_required("returns.view")
@feature_required("returns")
def detail(return_id):
    row = returns.get_return_or_404(return_id)
    sale = payment_service.get_sale_for_tenant(row.sale_id)
    captured = [p for p in sale.payments if p.status in ("captured", "partially_refunded")]
    return render_template(
        "returns/detail.html", sales_return=row, sale=sale, captured=captured,
        errors={}, refund_key=secrets.token_urlsafe(24),
    )
