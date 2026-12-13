import json

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace, Resident
from ..security import permission_required
from ..services import access as svc
from ..services.access import quote_exit
from ..utils import BusinessError, Form, normalize_plate, paginate, parse_date_arg, range_bounds, utcnow

bp = Blueprint("access", __name__, url_prefix="/accesos")


def _free_spaces(kind="visitor", vehicle_type="car", vehicle=None):
    occ = svc._occupied_ids()
    return [s for s in db.session.scalars(select(ParkingSpace).order_by(ParkingSpace.code))
            if svc.space_block_reason(s, kind, vehicle_type, vehicle, occ) is None]


@bp.route("/")
@permission_required("access.operate")
def console():
    """Consola del vigilante: ingreso y salida en pocos segundos."""
    inside = db.session.scalars(select(AccessSession).where(AccessSession.exit_at.is_(None)).order_by(
        AccessSession.entry_at.desc())).all()
    spaces = {t: [{"id": s.id, "code": s.code, "label": f"{s.code} · {s.location}"} for s in _free_spaces("visitor", t)]
              for t in C.VEHICLE_TYPES}
    residents = db.session.scalars(select(Resident).where(Resident.status == "active").order_by(
        Resident.tower, Resident.unit)).all()
    return render_template("access/console.html", inside=inside, visitor_spaces=spaces, residents=residents,
                           form=Form())


@bp.get("/consulta-placa")
@permission_required("access.operate")
def plate_lookup():
    info = svc.lookup_plate(request.args.get("plate", ""))
    if info.get("registered") and not info.get("open_session_id"):
        v_spaces = _free_spaces("resident", info["vehicle_type"],
                                db.session.scalar(select(svc.Vehicle).where(svc.Vehicle.plate == info["plate"])))
        info["spaces"] = [{"id": s.id, "code": s.code, "label": f"{s.code} · {s.location}"} for s in v_spaces]
    return jsonify(info)


@bp.post("/entrada")
@permission_required("access.operate")
def entry():
    f = request.form
    try:
        sess = svc.register_entry(
            f.get("plate", ""), user=current_user, kind=f.get("kind") or None, vehicle_type=f.get("vehicle_type") or None,
            space_id=int(f["space_id"]) if (f.get("space_id") or "").isdigit() else None,
            visitor_name=(f.get("visitor_name") or "").strip()[:120] or None,
            host_resident_id=int(f["host_resident_id"]) if (f.get("host_resident_id") or "").isdigit() else None,
            notes=(f.get("notes") or "").strip()[:200] or None)
        flash(f"Ingreso registrado: {sess.plate} → parqueadero {sess.space.code}.", "success")
        if getattr(sess, "overdue_monthly", 0):
            flash(f"Atención: el residente tiene {sess.overdue_monthly} mensualidad(es) vencida(s). Informe a administración.", "warning")
    except BusinessError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("access.console"))


@bp.route("/<int:session_id>/salida", methods=["GET", "POST"])
@permission_required("access.operate")
def exit_(session_id):
    sess = db.get_or_404(AccessSession, session_id)
    if sess.exit_at:
        flash("Esa sesión ya tiene salida registrada.", "warning")
        return redirect(url_for("access.console"))
    if request.method == "POST":
        try:
            sess, charge, liq = svc.register_exit(sess, user=current_user)
        except BusinessError as e:
            db.session.rollback()
            flash(str(e), "danger")
            return redirect(url_for("access.console"))
        if charge:
            flash(f"Salida registrada. Valor a pagar: ${charge.amount:,}".replace(",", "."), "success")
            return redirect(url_for("payments.collect", charge_id=charge.id))
        flash("Salida registrada. Sin cobro.", "success")
        return redirect(url_for("access.console"))
    try:
        liq = quote_exit(sess)
    except BusinessError as e:
        flash(str(e), "danger")
        return redirect(url_for("access.console"))
    return render_template("access/exit.html", s=sess, liq=liq, now=utcnow())


@bp.route("/historial")
@permission_required("access.operate")
def history():
    q = normalize_plate(request.args.get("q"))
    kind = request.args.get("kind", "")
    state = request.args.get("state", "")
    d_from, d_to = parse_date_arg(request.args.get("from")), parse_date_arg(request.args.get("to"))
    stmt = select(AccessSession).order_by(AccessSession.entry_at.desc())
    if q:
        stmt = stmt.where(AccessSession.plate.contains(q))
    if kind in C.KINDS:
        stmt = stmt.where(AccessSession.kind == kind)
    if state == "inside":
        stmt = stmt.where(AccessSession.exit_at.is_(None))
    elif state == "closed":
        stmt = stmt.where(AccessSession.exit_at.is_not(None))
    start, end = range_bounds(d_from, d_to)
    if start:
        stmt = stmt.where(AccessSession.entry_at >= start)
    if end:
        stmt = stmt.where(AccessSession.entry_at < end)
    page = paginate(stmt, request.args.get("page", 1, type=int))
    return render_template("access/history.html", page=page, q=q, kind=kind, state=state,
                           d_from=request.args.get("from", ""), d_to=request.args.get("to", ""))
