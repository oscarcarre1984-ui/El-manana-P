from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from io import BytesIO
from sqlalchemy import or_, select

from .. import constants as C
from ..extensions import db
from ..models import Charge, Payment, Resident
from ..security import permission_required
from ..services import payments as svc
from ..services import reports
from ..services import settings as cfg
from ..utils import BusinessError, Form, normalize_plate, paginate, parse_date_arg, range_bounds

bp = Blueprint("payments", __name__, url_prefix="/pagos")


@bp.route("/")
@permission_required("payments.view")
def index():
    """Cobros: pendientes, pagados y vencidos."""
    q = (request.args.get("q") or "").strip()[:60]
    state = request.args.get("state", "")
    stmt = select(Charge).order_by(Charge.created_at.desc())
    if q:
        plate = normalize_plate(q)
        stmt = stmt.where(or_(Charge.plate.contains(plate or "__"), Charge.number.ilike(f"%{q}%"),
                              Charge.resident_id.in_(select(Resident.id).where(Resident.full_name.ilike(f"%{q}%")))))
    from ..utils import local_today
    if state == "pending":
        stmt = stmt.where(Charge.status == "pending", Charge.due_date >= local_today())
    elif state == "overdue":
        stmt = stmt.where(Charge.status == "pending", Charge.due_date < local_today())
    elif state in ("paid", "void"):
        stmt = stmt.where(Charge.status == state)
    page = paginate(stmt, request.args.get("page", 1, type=int))
    return render_template("payments/index.html", page=page, q=q, state=state)


@bp.route("/historial")
@permission_required("payments.view")
def history():
    q = normalize_plate(request.args.get("q"))
    rid = request.args.get("resident", type=int)
    d_from, d_to = parse_date_arg(request.args.get("from")), parse_date_arg(request.args.get("to"))
    method = request.args.get("method", "")
    rec = request.args.get("rec", "")
    stmt = select(Payment).join(Charge).order_by(Payment.paid_at.desc())
    if q:
        stmt = stmt.where(Charge.plate.contains(q))
    if rid:
        stmt = stmt.where(Charge.resident_id == rid)
    if method in C.PAYMENT_METHODS:
        stmt = stmt.where(Payment.method == method)
    if rec in ("yes", "no"):
        stmt = stmt.where(Payment.reconciled.is_(rec == "yes"), Payment.status == "valid")
    start, end = range_bounds(d_from, d_to)
    if start:
        stmt = stmt.where(Payment.paid_at >= start)
    if end:
        stmt = stmt.where(Payment.paid_at < end)
    page = paginate(stmt, request.args.get("page", 1, type=int))
    residents = db.session.scalars(select(Resident).order_by(Resident.full_name)).all()
    return render_template("payments/history.html", page=page, q=q, rid=rid, method=method, rec=rec,
                           d_from=request.args.get("from", ""), d_to=request.args.get("to", ""), residents=residents)


@bp.route("/cobro/<int:charge_id>", methods=["GET", "POST"])
@permission_required("payments.collect")
def collect(charge_id):
    charge = db.get_or_404(Charge, charge_id)
    form = Form(request.form)
    if request.method == "POST":
        method = form.choice("method", "El medio de pago", C.PAYMENT_METHODS)
        amount = form.integer("amount", "El valor", required=False, min_value=1, max_value=100_000_000)
        ref = form.text("reference", "La referencia", max_len=80)
        if form.ok:
            try:
                p = svc.register_payment(charge.id, amount=amount, method=method, user=current_user, reference=ref)
                flash(f"Pago registrado. Comprobante {p.receipt_number}.", "success")
                if cfg.get("receipt_autoprint") == "1":
                    return redirect(url_for("payments.receipt_print", payment_id=p.id, print=1))
                return redirect(url_for("payments.receipt", payment_id=p.id))
            except BusinessError as e:
                db.session.rollback()
                form.error("amount", str(e))
    return render_template("payments/collect.html", c=charge, form=form)


def _back_url():
    return url_for("access.console") if current_user.can("access.operate") else url_for("payments.index")


@bp.route("/comprobante/<int:payment_id>")
@permission_required("payments.collect")
def receipt(payment_id):
    p = db.get_or_404(Payment, payment_id)
    return render_template("payments/receipt.html", p=p, print_url=url_for("payments.receipt_print", payment_id=p.id),
                           pdf_url=url_for("payments.receipt_pdf", payment_id=p.id), back_url=_back_url())


@bp.route("/comprobante/<int:payment_id>/imprimir")
@permission_required("payments.collect")
def receipt_print(payment_id):
    """Vista mínima optimizada para imprimir (tiquete 80 mm o carta, según la configuración)."""
    p = db.get_or_404(Payment, payment_id)
    return render_template("payments/receipt_print.html", p=p, autoprint=request.args.get("print") == "1",
                           pdf_url=url_for("payments.receipt_pdf", payment_id=p.id), back_url=_back_url())


@bp.route("/comprobante/<int:payment_id>.pdf")
@permission_required("payments.collect")
def receipt_pdf(payment_id):
    p = db.get_or_404(Payment, payment_id)
    return send_file(BytesIO(reports.receipt_pdf(p)), mimetype="application/pdf",
                     download_name=f"{p.receipt_number}.pdf")


@bp.post("/<int:payment_id>/anular")
@permission_required("payments.void")
def void_payment(payment_id):
    try:
        svc.void_payment(payment_id, user=current_user, reason=request.form.get("reason", ""))
        flash("Pago anulado; el cobro volvió a quedar pendiente.", "success")
    except BusinessError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(request.referrer or url_for("payments.history"))


@bp.post("/cobro/<int:charge_id>/anular")
@permission_required("payments.void")
def void_charge(charge_id):
    try:
        svc.void_charge(charge_id, user=current_user, reason=request.form.get("reason", ""))
        flash("Cobro anulado.", "success")
    except BusinessError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("payments.index"))


@bp.route("/conciliacion", methods=["GET", "POST"])
@permission_required("payments.reconcile")
def reconciliation():
    if request.method == "POST":
        ids = [int(x) for x in request.form.getlist("payment_id") if x.isdigit()]
        undo = request.form.get("action") == "undo"
        if not ids:
            flash("Seleccione al menos un pago.", "warning")
        else:
            n = svc.reconcile(ids, user=current_user, reference=request.form.get("reference"), undo=undo)
            flash(f"{n} pago(s) {'desconciliados' if undo else 'conciliados'}.", "success")
        return redirect(url_for("payments.reconciliation", **{k: v for k, v in request.args.items()}))
    d_from, d_to = parse_date_arg(request.args.get("from")), parse_date_arg(request.args.get("to"))
    method = request.args.get("method", "")
    show = request.args.get("show", "pending")
    stmt = select(Payment).where(Payment.status == "valid").order_by(Payment.paid_at)
    if show == "pending":
        stmt = stmt.where(Payment.reconciled.is_(False))
    elif show == "done":
        stmt = stmt.where(Payment.reconciled.is_(True))
    if method in C.PAYMENT_METHODS:
        stmt = stmt.where(Payment.method == method)
    start, end = range_bounds(d_from, d_to)
    if start:
        stmt = stmt.where(Payment.paid_at >= start)
    if end:
        stmt = stmt.where(Payment.paid_at < end)
    payments = db.session.scalars(stmt.limit(500)).all()
    totals = {}
    for p in payments:
        totals[p.method] = totals.get(p.method, 0) + p.amount
    return render_template("payments/reconciliation.html", payments=payments, totals=totals, method=method, show=show,
                           d_from=request.args.get("from", ""), d_to=request.args.get("to", ""),
                           problems=svc.verify_integrity())
