from flask import Blueprint, abort, g, render_template
from app.blueprints.common import period_from_request
from app.services import shop_media
from app.services.reports import dashboard_data
from app.services.permissions import has_permission

bp = Blueprint("dashboard", __name__)


@bp.get("/")
def index():
    if getattr(g, "user", None) is None:
        return render_template("home.html")
    if not has_permission("dashboard.view"):
        abort(403)
    period = period_from_request()
    highlights = []
    if has_permission("insights.view"):
        from app.services import insights
        highlights = insights.generate_insights()[:3]
    shop = shop_media.shop_profile()
    vault = None
    if has_permission("payments.view"):
        from app.services import vault as vault_service
        vault = vault_service.vault_summary(
            period_key=period.key,
            date_from=period.start.isoformat(),
            date_to=period.end.isoformat(),
        )
    return render_template(
        "dashboard.html",
        data=dashboard_data(period),
        period=period,
        highlights=highlights,
        shop=shop,
        vault=vault,
    )
