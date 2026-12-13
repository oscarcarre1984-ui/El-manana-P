"""Módulo del súper usuario: licencias, apariencia y corrección de transacciones."""
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, logout_user
from sqlalchemy import or_, select

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, Charge, License, Payment
from ..security import permission_required
from ..services import audit
from ..services import license as lic
from ..services import settings as cfg
from ..services import transactions as tx
from ..utils import BusinessError, Form, local_today, normalize_plate, paginate, to_local

bp = Blueprint("super", __name__, url_prefix="/super")
perm = permission_required("super.manage")


def _dt_input(dt) -> str:
    return to_local(dt).strftime("%Y-%m-%dT%H:%M") if dt else ""


@bp.route("/")
@perm
def home():
    return render_template("super/home.html", state=lic.current(), licenses=db.session.scalars(
        select(License).order_by(License.ends_on.desc()).limit(5)).all(),
        counts={"payments": db.session.scalar(select(db.func.count(Payment.id))),
                "charges": db.session.scalar(select(db.func.count(Charge.id))),
                "sessions": db.session.scalar(select(db.func.count(AccessSession.id)))})


# --------------------------------------------------------------------------- licencia bloqueada (pública)
@bp.route("/licencia-vencida")
def license_blocked():
    state = lic.current()
    if not state.blocked and current_user.is_authenticated:
        return redirect(url_for("main.index"))
    if current_user.is_authenticated and current_user.role != C.ROLE_SUPER:
        logout_user()  # la página pública solo se muestra sin sesión
    return render_template("super/blocked.html", state=state), 402


# --------------------------------------------------------------------------- licencias
def _parse_license(form: Form) -> dict:
    d = dict(name=form.text("name", "El nombre", required=True, max_len=120),
             starts_on=form.date("starts_on", "La fecha de inicio", True),
             ends_on=form.date("ends_on", "La fecha de vencimiento", True),
             status=form.choice("status", "El estado", {"active": "Activa", "suspended": "Suspendida"}, default="active"),
             notes=form.text("notes", "Las notas", max_len=300))
    if form.ok and d["ends_on"] < d["starts_on"]:
        form.error("ends_on", "El vencimiento no puede ser anterior al inicio.")
    return d


@bp.route("/licencias")
@perm
def licenses():
    rows = db.session.scalars(select(License).order_by(License.ends_on.desc())).all()
    return render_template("super/licenses.html", rows=rows, state=lic.current(), today=local_today())


@bp.route("/licencias/nueva", methods=["GET", "POST"])
@perm
def license_create():
    today = local_today()
    form = Form(request.form if request.method == "POST" else {
        "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=365)).isoformat(), "status": "active"})
    if request.method == "POST":
        d = _parse_license(form)
        if form.ok:
            row = License(**d, created_by=current_user.username)
            db.session.add(row)
            db.session.flush()
            audit.log("license.create", "license", row.id, {k: str(v) for k, v in d.items()})
            db.session.commit()
            flash("Licencia registrada.", "success")
            return redirect(url_for("super.licenses"))
    return render_template("super/license_form.html", form=form, row=None)


@bp.route("/licencias/<int:license_id>/editar", methods=["GET", "POST"])
@perm
def license_edit(license_id):
    row = db.get_or_404(License, license_id)
    form = Form(request.form if request.method == "POST" else {
        "name": row.name, "starts_on": row.starts_on.isoformat(), "ends_on": row.ends_on.isoformat(),
        "status": row.status, "notes": row.notes or ""})
    if request.method == "POST":
        d = _parse_license(form)
        if form.ok:
            before = {k: str(getattr(row, k)) for k in d}
            for k, v in d.items():
                setattr(row, k, v)
            audit.log("license.update", "license", row.id, audit.diff(before, {k: str(v) for k, v in d.items()}))
            db.session.commit()
            flash("Licencia actualizada.", "success")
            return redirect(url_for("super.licenses"))
    return render_template("super/license_form.html", form=form, row=row)


@bp.post("/licencias/<int:license_id>/extender")
@perm
def license_extend(license_id):
    row = db.get_or_404(License, license_id)
    months = request.form.get("months", type=int)
    if months not in (1, 3, 6, 12, 24):
        flash("Periodo de extensión no válido.", "danger")
        return redirect(url_for("super.licenses"))
    old = row.ends_on
    # suma de meses calendario, ajustando al último día del mes si hace falta
    y, m = divmod(old.month - 1 + months, 12)
    year, month = old.year + y, m + 1
    from calendar import monthrange
    row.ends_on = old.replace(year=year, month=month, day=min(old.day, monthrange(year, month)[1]))
    row.status = "active"
    audit.log("license.extend", "license", row.id, {"months": months, "from": str(old), "to": str(row.ends_on)})
    db.session.commit()
    flash(f"Licencia extendida hasta {row.ends_on.strftime('%d/%m/%Y')}.", "success")
    return redirect(url_for("super.licenses"))


@bp.post("/licencias/<int:license_id>/eliminar")
@perm
def license_delete(license_id):
    row = db.get_or_404(License, license_id)
    audit.log("license.delete", "license", row.id, {"name": row.name, "ends_on": str(row.ends_on)})
    db.session.delete(row)
    db.session.commit()
    flash("Licencia eliminada.", "success")
    return redirect(url_for("super.licenses"))


# --------------------------------------------------------------------------- apariencia
@bp.route("/apariencia", methods=["GET", "POST"])
@perm
def appearance():
    form = Form(request.form if request.method == "POST" else cfg.all_settings())
    if request.method == "POST":
        values = {}
        for key, limit in cfg.LIMITS.items():
            v = form.text(key, key, required=key in ("app_name", "org_name"), max_len=limit)
            values[key] = v or ""
        try:
            values["brand_color"] = cfg.validate_color(form._raw("brand_color"))
        except BusinessError as e:
            form.error("brand_color", str(e))
        values["receipt_format"] = form.choice("receipt_format", "El formato", {"ticket": "", "carta": ""}) or "ticket"
        values["receipt_autoprint"] = "1" if form.flag("receipt_autoprint") else "0"
        values["license_grace_days"] = str(form.integer("license_grace_days", "Los días de gracia", False, 0, 60, 3))
        upload = request.files.get("logo")
        if form.ok:
            try:
                if upload and upload.filename:
                    cfg.save_logo(upload.read(cfg.MAX_LOGO_BYTES + 1))
                elif request.form.get("remove_logo") == "1":
                    cfg.remove_logo()
            except BusinessError as e:
                form.error("logo", str(e))
        if form.ok:
            before = {k: cfg.get(k) for k in values}
            cfg.save(values)
            audit.log("settings.update", "settings", None, {
                "changes": audit.diff(before, values), "logo": bool(upload and upload.filename),
                "logo_removed": request.form.get("remove_logo") == "1"})
            db.session.commit()
            flash("Apariencia actualizada.", "success")
            return redirect(url_for("super.appearance"))
        flash("Revise los campos marcados.", "danger")
    return render_template("super/appearance.html", form=form)


# --------------------------------------------------------------------------- transacciones
@bp.route("/transacciones")
@perm
def transactions():
    tab = request.args.get("tab", "payments")
    q = (request.args.get("q") or "").strip()[:40]
    plate = normalize_plate(q)
    if tab == "charges":
        stmt = select(Charge).order_by(Charge.id.desc())
        if q:
            stmt = stmt.where(or_(Charge.number.ilike(f"%{q}%"), Charge.plate.contains(plate or "__")))
    elif tab == "sessions":
        stmt = select(AccessSession).order_by(AccessSession.id.desc())
        if q:
            stmt = stmt.where(AccessSession.plate.contains(plate or "__"))
    else:
        tab = "payments"
        stmt = select(Payment).order_by(Payment.id.desc())
        if q:
            stmt = stmt.join(Charge).where(or_(Payment.receipt_number.ilike(f"%{q}%"), Charge.plate.contains(plate or "__")))
    return render_template("super/transactions.html", page=paginate(stmt, request.args.get("page", 1, type=int)),
                           tab=tab, q=q)


def _run(action, ok_msg, back, **kw):
    try:
        action(user=current_user, password=request.form.get("password", ""), reason=request.form.get("reason", ""), **kw)
        flash(ok_msg, "success")
        return True
    except BusinessError as e:
        db.session.rollback()
        flash(str(e), "danger")
        return False


@bp.route("/pagos/<int:payment_id>/editar", methods=["GET", "POST"])
@perm
def payment_edit(payment_id):
    p = db.get_or_404(Payment, payment_id)
    form = Form(request.form if request.method == "POST" else {
        "amount": p.amount, "method": p.method, "reference": p.reference or "", "paid_at": _dt_input(p.paid_at)})
    if request.method == "POST":
        amount = form.integer("amount", "El valor", True, 1, 100_000_000)
        method = form.choice("method", "El medio", C.PAYMENT_METHODS)
        ref = form.text("reference", "La referencia", max_len=80)
        when = form.datetime_local("paid_at", "La fecha del pago", True)
        if form.ok and _run(tx.update_payment, "Pago modificado.", None, payment_id=p.id, amount=amount, method=method,
                            reference=ref, paid_at_local=when):
            return redirect(url_for("super.transactions", tab="payments"))
    return render_template("super/payment_edit.html", form=form, p=p)


@bp.route("/cobros/<int:charge_id>/editar", methods=["GET", "POST"])
@perm
def charge_edit(charge_id):
    c = db.get_or_404(Charge, charge_id)
    form = Form(request.form if request.method == "POST" else {
        "amount": c.amount, "concept": c.concept, "due_date": c.due_date.isoformat()})
    if request.method == "POST":
        amount = form.integer("amount", "El valor", True, 0, 100_000_000)
        concept = form.text("concept", "El concepto", required=True, max_len=200)
        due = form.date("due_date", "La fecha límite", True)
        if form.ok and _run(tx.update_charge, "Cobro modificado.", None, charge_id=c.id, amount=amount, concept=concept,
                            due_date=due):
            return redirect(url_for("super.transactions", tab="charges"))
    return render_template("super/charge_edit.html", form=form, c=c)


@bp.route("/movimientos/<int:session_id>/editar", methods=["GET", "POST"])
@perm
def session_edit(session_id):
    s = db.get_or_404(AccessSession, session_id)
    form = Form(request.form if request.method == "POST" else {
        "entry_at": _dt_input(s.entry_at), "exit_at": _dt_input(s.exit_at), "recalc": "1"})
    if request.method == "POST":
        entry = form.datetime_local("entry_at", "La entrada", True)
        exit_ = form.datetime_local("exit_at", "La salida", s.exit_at is not None)
        if form.ok and _run(tx.update_session, "Movimiento modificado.", None, session_id=s.id, entry_local=entry,
                            exit_local=exit_, recalc=form.flag("recalc")):
            return redirect(url_for("super.transactions", tab="sessions"))
    return render_template("super/session_edit.html", form=form, s=s)


_DELETERS = {
    "payments": (tx.delete_payment, Payment, "payment_id", "Pago eliminado."),
    "charges": (tx.delete_charge, Charge, "charge_id", "Cobro eliminado (con sus pagos)."),
    "sessions": (tx.delete_session, AccessSession, "session_id", "Movimiento eliminado (con su cobro y pagos)."),
}


@bp.route("/eliminar/<kind>/<int:obj_id>", methods=["GET", "POST"])
@perm
def delete(kind, obj_id):
    if kind not in _DELETERS:
        abort(404)
    fn, model, arg, msg = _DELETERS[kind]
    obj = db.get_or_404(model, obj_id)
    if request.method == "POST":
        if _run(fn, msg, None, **{arg: obj.id}):
            return redirect(url_for("super.transactions", tab=kind))
    return render_template("super/delete.html", kind=kind, obj=obj)


@bp.route("/transacciones/borrar-todo", methods=["GET", "POST"])
@perm
def wipe():
    counts = {"payments": db.session.scalar(select(db.func.count(Payment.id))),
              "charges": db.session.scalar(select(db.func.count(Charge.id))),
              "sessions": db.session.scalar(select(db.func.count(AccessSession.id)))}
    if request.method == "POST":
        try:
            deleted, bk = tx.wipe_all(user=current_user, password=request.form.get("password", ""),
                                      reason=request.form.get("reason", ""), phrase=request.form.get("phrase", ""),
                                      reset_counters=request.form.get("reset_counters") == "1")
            flash(f"Se borraron {deleted['sessions']} movimientos, {deleted['charges']} cobros y "
                  f"{deleted['payments']} pagos." + (f" Copia previa: {bk}." if bk else ""), "success")
            return redirect(url_for("super.home"))
        except BusinessError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("super/wipe.html", counts=counts, phrase=tx.WIPE_PHRASE)
