from flask import Blueprint, render_template

from app.services import insights
from app.services.permissions import permission_required

bp = Blueprint("insights", __name__, url_prefix="/insights")


@bp.get("")
@permission_required("insights.view")
def index():
    return render_template("insights.html", items=insights.generate_insights())
