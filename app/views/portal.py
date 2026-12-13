from io import BytesIO

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace, Payment
from ..security import permission_required
from ..services import payments as pay
from ..services import reports
from ..utils import BusinessError, paginate

bp = Blueprint("portal", __name__, url_prefix="/portal")


def _resident_id() -> int:
    if not current_user.resident_id:
        abort(403)
    return current_user.resident_id


@bp.route("/")
@permission_required("portal.use")
def home():
    rid = _resident_id()
    r = current_user.resident
    pending = db.session.scalars(select(Charge).where(Charge.resident_id == rid, Charge.status == "pending").order_by(
        Charge.due_date)).all()
    inside = db.session.scalars(select(AccessSession).where(
        AccessSession.resident_id == rid, AccessSession.kind == "resident", AccessSession.exit_at.is_(None))).all()
    return render_template("portal/home.html", r=r, pending=pending, inside=inside,
                           total=sum(c.balance for c in pending))


@bp.route("/disponibilidad")
@permission_required("portal.use")
def availability():
    _resident_id()
    spaces = db.session.scalars(select(ParkingSpace).where(ParkingSpace.category != "private").order_by(
        ParkingSpace.code)).all()
    # Solo se expone el estado, nunca placas de otros residentes
    cards = [{"code": s.code, "location": s.location, "category": s.category_label, "status": s.effective_status}
             for s in spaces]
    count = {k: sum(1 for c in cards if c["status"] == k) for k in C.SPACE_STATUS}
    return render_template("portal/availability.html", cards=cards, count=count)


@bp.route("/movimientos")
@permission_required("portal.use")
def movements():
    rid = _resident_id()
    stmt = select(AccessSession).where(AccessSession.resident_id == rid).order_by(AccessSession.entry_at.desc())
    page = paginate(stmt, request.args.get("page", 1, type=int))
    return render_template("portal/movements.html", page=page)


@bp.route("/cobros")
@permission_required("portal.use")
def charges():
    rid = _resident_id()
    rows = db.session.scalars(select(Charge).where(Charge.resident_id == rid, Charge.status != "void").order_by(
        Charge.created_at.desc())).all()
    return render_template("portal/charges.html", rows=rows, gateway=pay.get_gateway())


@bp.post("/cobros/<int:charge_id>/pagar")
@permission_required("portal.use")
def pay_online(charge_id):
    c = db.get_or_404(Charge, charge_id)
    if c.resident_id != _resident_id():
        abort(404)
    try:
        intent = pay.create_intent(c)
        url = pay.get_gateway().create_checkout(intent, url_for("portal.charges", _external=True))
        return redirect(url)
    except BusinessError as e:
        flash(str(e), "warning")
    return redirect(url_for("portal.charges"))


@bp.route("/pagos")
@permission_required("portal.use")
def payments():
    rid = _resident_id()
    stmt = select(Payment).join(Charge).where(Charge.resident_id == rid).order_by(Payment.paid_at.desc())
    page = paginate(stmt, request.args.get("page", 1, type=int))
    return render_template("portal/payments.html", page=page)


@bp.route("/comprobante/<int:payment_id>/imprimir")
@permission_required("portal.use")
def receipt_print(payment_id):
    p = db.get_or_404(Payment, payment_id)
    if p.charge.resident_id != _resident_id():
        abort(404)
    return render_template("payments/receipt_print.html", p=p, autoprint=request.args.get("print") == "1",
                           pdf_url=url_for("portal.receipt", payment_id=p.id), back_url=url_for("portal.payments"))


@bp.route("/comprobante/<int:payment_id>.pdf")
@permission_required("portal.use")
def receipt(payment_id):
    p = db.get_or_404(Payment, payment_id)
    if p.charge.resident_id != _resident_id():
        abort(404)  # no revela si existe
    return send_file(BytesIO(reports.receipt_pdf(p)), mimetype="application/pdf", download_name=f"{p.receipt_number}.pdf")
