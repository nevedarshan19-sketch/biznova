import re
import secrets

from flask import Blueprint, flash, g, redirect, render_template, request
from sqlalchemy import or_, select

from app.blueprints.common import attempt, page_number, period_from_request, search_term
from app.blueprints.guards import active_required
from app.extensions import db
from app.models import BusinessSettings, Product, Purchase, Sale, SalesReturn
from app.security import login_required
from app.services import purchases, sales, tenancy
from app.services.clock import business_today
from app.services.permissions import permission_required

sales_bp = Blueprint("sales", __name__, url_prefix="/sales")
purchases_bp = Blueprint("purchases", __name__, url_prefix="/purchases")


def transaction_list(kind):
    model = Sale if kind == "sale" else Purchase
    party = model.customer_name if kind == "sale" else model.supplier_name
    period = period_from_request()
    stmt = select(model).where(
        model.tenant_id == tenancy.current_tenant_id(),
        model.business_date >= period.start, model.business_date <= period.end,
    )
    status = request.args.get("status", "all")
    if status in {"completed", "voided"}:
        stmt = stmt.where(model.status == status)
    term = search_term()
    if term:
        clauses = [model.reference.contains(term, autoescape=True), party.contains(term, autoescape=True)]
        if kind == "sale":
            clauses.extend([Sale.invoice_no.contains(term, autoescape=True), Sale.customer_gstin.contains(term, autoescape=True)])
        else:
            clauses.append(Purchase.supplier_gstin.contains(term, autoescape=True))
        stmt = stmt.where(or_(*clauses))
    pagination = db.paginate(
        stmt.order_by(model.business_date.desc(), model.id.desc()),
        page=page_number(), per_page=12, error_out=False,
    )
    return render_template("transactions/list.html", kind=kind, pagination=pagination, period=period)


def transaction_form(kind):
    errors, status = {}, 200
    if request.method == "POST":
        result, errors, status = attempt(
            lambda: (sales.create_sale if kind == "sale" else purchases.create_purchase)(
                request.form, g.user.id, request.form.get("idempotency_key", "")
            )
        )
        if not errors:
            transaction, created = result
            if kind == "sale" and created:
                method = (request.form.get("payment_method") or "").strip().lower()
                if method == "cash" and transaction.amount_paid_paise > 0:
                    flash("Sale recorded and the cash payment was added to the cash book.", "success")
                elif method in ("upi", "other", "bank"):
                    flash("Sale recorded as unpaid. Enter the verified payment reference to reconcile it; the invoice will not be marked paid until then.", "info")
                    return redirect(f"/payments/reconcile/{transaction.id}", code=303)
                elif method == "razorpay":
                    flash("Sale recorded as unpaid. Create the Razorpay request and verify it from the invoice Payments section before it is marked paid.", "info")
                    return redirect(f"/sales/{transaction.id}#payments", code=303)
                else:
                    flash("Transaction recorded.", "success")
            else:
                flash("Transaction recorded." if created else "This request was already recorded. Showing the original transaction.", "success")
            return redirect(f"/{'sales' if kind == 'sale' else 'purchases'}/{transaction.id}", code=303)
        form = request.form
        rows = {}
        for key, value in form.items():
            match = re.fullmatch(r"items\[([0-9]{1,6})\]\[(product_id|variant_id|quantity|price|cost)\]", key)
            if match:
                rows.setdefault(int(match[1]), {})[match[2]] = value
        item_rows = [{"index": index, **row} for index, row in sorted(rows.items())]
    else:
        form = {
            "idempotency_key": secrets.token_urlsafe(24),
            "business_date": business_today(g.business.timezone).isoformat(),
            "discount": "0.00", "amount_paid": "0.00", "payment_method": "cash",
        }
        item_rows = [{"index": 0, "product_id": "", "variant_id": "", "quantity": "1", "price": "", "cost": ""}]
    tenant_id = tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    available = db.session.scalars(
        select(Product).where(
            Product.tenant_id == tenant_id, Product.is_archived.is_(False)
        ).order_by(Product.name)
    ).all()
    return render_template(
        "transactions/form.html", kind=kind, products=available, item_rows=item_rows,
        form=form, errors=errors, settings=settings,
    ), status


def transaction_detail(kind, transaction_id, void=False):
    transaction = sales.get_sale_or_404(transaction_id) if kind == "sale" else purchases.get_purchase_or_404(transaction_id)
    errors, status = {}, 200
    if void:
        _, errors, status = attempt(
            lambda: (sales.void_sale if kind == "sale" else purchases.void_purchase)(
                transaction_id, request.form.get("reason", ""), g.user.id
            )
        )
        if not errors:
            flash("Transaction voided. Inventory reversal recorded.", "success")
            return redirect(f"/{'sales' if kind == 'sale' else 'purchases'}/{transaction_id}", code=303)
    returns = []
    sale_payments = []
    extra = {}
    if kind == "sale":
        from app.services import payments as payment_service
        returns = db.session.scalars(
            select(SalesReturn).where(
                SalesReturn.tenant_id == transaction.tenant_id, SalesReturn.sale_id == transaction.id
            ).order_by(SalesReturn.id.desc())
        ).all()
        sale_payments = sorted(transaction.payments, key=lambda p: p.id, reverse=True)
        extra = {
            "payment_outstanding": payment_service.outstanding_paise(transaction),
            "payment_balance": payment_service.invoice_balance_paise(transaction),
            "provider_live": bool(payment_service.active_credentials()),
            "manual_config": payment_service.active_manual_config(),
            "idempotency_key": secrets.token_urlsafe(24),
        }
    return render_template(
        "transactions/detail.html", transaction=transaction, kind=kind, errors=errors,
        returns=returns, sale_payments=sale_payments,
        form=request.form if request.method == "POST" else {},
        **extra,
    ), status


@sales_bp.get("")
@permission_required("sales.view")
def index():
    return transaction_list("sale")


@sales_bp.route("/new", methods=["GET", "POST"])
@permission_required("sales.manage")
@active_required
def create():
    return transaction_form("sale")


@sales_bp.get("/<int(min=1,max=2147483647):transaction_id>")
@permission_required("sales.view")
def detail(transaction_id):
    return transaction_detail("sale", transaction_id)


@sales_bp.post("/<int(min=1,max=2147483647):transaction_id>/void")
@permission_required("sales.void")
@active_required
def void(transaction_id):
    return transaction_detail("sale", transaction_id, void=True)


@purchases_bp.get("")
@permission_required("purchases.view")
def purchase_index():
    return transaction_list("purchase")


@purchases_bp.route("/new", methods=["GET", "POST"])
@permission_required("purchases.manage")
@active_required
def purchase_create():
    return transaction_form("purchase")


@purchases_bp.get("/<int(min=1,max=2147483647):transaction_id>")
@permission_required("purchases.view")
def purchase_detail(transaction_id):
    return transaction_detail("purchase", transaction_id)


@purchases_bp.post("/<int(min=1,max=2147483647):transaction_id>/void")
@permission_required("purchases.void")
@active_required
def purchase_void(transaction_id):
    return transaction_detail("purchase", transaction_id, void=True)
