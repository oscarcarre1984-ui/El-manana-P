from flask import Blueprint, jsonify, redirect, render_template, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace
from ..security import home_for, permission_required
from ..services import stats

bp = Blueprint("main", __name__)


@bp.route("/")
def index():
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login"))
    return redirect(home_for(current_user))


@bp.route("/dashboard")
@permission_required("dashboard.view")
def dashboard():
    k = stats.kpis()
    alerts = db.session.scalars(select(Charge).where(Charge.status == "pending").order_by(Charge.due_date).limit(8)).all()
    inside = db.session.scalars(select(AccessSession).where(AccessSession.exit_at.is_(None)).order_by(
        AccessSession.entry_at).limit(8)).all()
    return render_template("main/dashboard.html", k=k, alerts=[c for c in alerts if c.balance > 0], inside=inside)


@bp.route("/dashboard/data")
@permission_required("dashboard.view")
def dashboard_data():
    k = stats.kpis()
    return jsonify(kpis=k, income=stats.income_series(14), occupancy=stats.occupancy_series(),
                   hours=stats.entries_by_hour(14), methods=stats.method_breakdown(30),
                   spaces={"Ocupados": k["occupied"], "Disponibles": k["available"], "Reservados": k["reserved"],
                           "Fuera de servicio": k["out_of_service"]})
