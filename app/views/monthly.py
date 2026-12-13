"""Mensualidades de parqueaderos privados."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..security import permission_required
from ..services import monthly as svc
from ..utils import BusinessError

bp = Blueprint("monthly", __name__, url_prefix="/mensualidades")


@bp.route("/", methods=["GET", "POST"])
@permission_required("monthly.generate")
def index():
    period = request.values.get("period") or svc.current_period()
    try:
        svc.parse_period(period)
    except BusinessError as e:
        flash(str(e), "danger")
        period = svc.current_period()
    if request.method == "POST":
        res = svc.generate(period, user=current_user)
        flash(f"Mensualidades de {svc.period_label(period)}: {res['created']} generadas, {res['skipped']} ya existían"
              + (f", {res['no_tariff']} sin tarifa mensual configurada." if res["no_tariff"] else "."),
              "success" if res["created"] or not res["no_tariff"] else "warning")
        return redirect(url_for("monthly.index", period=period))
    rows = svc.plan(period)
    return render_template("monthly/index.html", rows=rows, period=period, label=svc.period_label(period),
                           pending_total=sum(r["charge"].balance for r in rows if r["charge"]),
                           missing=sum(1 for r in rows if not r["charge"]))
