from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import AuditLog, Resident, User
from ..security import permission_required, validate_password_strength
from ..services import audit
from ..services import backup as bk
from ..utils import BusinessError, Form, paginate, parse_date_arg, range_bounds

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/usuarios")
@permission_required("users.manage")
def users():
    stmt = select(User).order_by(User.role, User.username)
    if current_user.role != C.ROLE_SUPER:
        stmt = stmt.where(User.role != C.ROLE_SUPER)
    rows = db.session.scalars(stmt).all()
    return render_template("admin/users.html", users=rows)


def _assignable_roles() -> dict:
    """Solo un súper usuario puede crear o promover a otro súper usuario (evita escalada de privilegios)."""
    if current_user.role == C.ROLE_SUPER:
        return C.ROLES
    return {k: v for k, v in C.ROLES.items() if k != C.ROLE_SUPER}


def _parse_user(form: Form, creating: bool):
    d = dict(
        username=form.text("username", "El usuario", required=creating, max_len=40, min_len=3, lower=True,
                           pattern=r"[a-z0-9._-]+", msg="El usuario solo admite minúsculas, números, punto, guion."),
        full_name=form.text("full_name", "El nombre", required=True, max_len=120, min_len=3),
        email=form.email("email", "El correo"),
        role=form.choice("role", "El rol", _assignable_roles()),
        resident_id=form.ref_id("resident_id", "El residente"),
        active=form.flag("active"))
    if form.ok and d["role"] == C.ROLE_RESIDENT and not d["resident_id"]:
        form.error("resident_id", "Un usuario residente debe estar vinculado a un residente.")
    if d["role"] != C.ROLE_RESIDENT:
        d["resident_id"] = None
    pw = request.form.get("password", "")
    if creating or pw:
        err = validate_password_strength(pw)
        if err:
            form.error("password", err)
    return d, pw


@bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@permission_required("users.manage")
def user_create():
    form = Form(request.form if request.method == "POST" else {"active": "1"})
    if request.method == "POST":
        d, pw = _parse_user(form, True)
        if form.ok and db.session.scalar(select(User).where(User.username == d["username"])):
            form.error("username", "El usuario ya existe.")
        if form.ok and d["resident_id"] and not db.session.get(Resident, d["resident_id"]):
            form.error("resident_id", "El residente no existe.")
        if form.ok:
            u = User(**d, must_change_password=True)
            u.set_password(pw)
            db.session.add(u)
            db.session.flush()
            audit.log("user.create", "user", u.id, {"username": u.username, "role": u.role})
            db.session.commit()
            flash("Usuario creado. Deberá cambiar su contraseña al primer ingreso.", "success")
            return redirect(url_for("admin.users"))
    return render_template("admin/user_form.html", form=form, user=None, resident_options=[(r.id, r.full_name) for r in _residents()], roles=_assignable_roles())


def _residents():
    return db.session.scalars(select(Resident).where(Resident.status == "active").order_by(Resident.full_name)).all()


@bp.route("/usuarios/<int:user_id>/editar", methods=["GET", "POST"])
@permission_required("users.manage")
def user_edit(user_id):
    u = db.get_or_404(User, user_id)
    if u.role == C.ROLE_SUPER and current_user.role != C.ROLE_SUPER:
        abort(403)
    form = Form(request.form if request.method == "POST" else {
        "username": u.username, "full_name": u.full_name, "email": u.email or "", "role": u.role,
        "resident_id": u.resident_id or "", "active": "1" if u.active else ""})
    if request.method == "POST":
        d, pw = _parse_user(form, False)
        d.pop("username", None)
        if form.ok and u.id == current_user.id and (not d["active"] or d["role"] != u.role):
            form.error("role", "No puede desactivarse ni cambiar su propio rol.")
        if form.ok:
            before = {k: getattr(u, k) for k in d}
            for k, v in d.items():
                setattr(u, k, v)
            changes = audit.diff(before, d)
            if pw:
                u.set_password(pw)
                u.must_change_password = True
                u.failed_logins, u.locked_until = 0, None
                changes["password"] = ["***", "restablecida"]
            audit.log("user.update", "user", u.id, changes)
            db.session.commit()
            flash("Usuario actualizado.", "success")
            return redirect(url_for("admin.users"))
    return render_template("admin/user_form.html", form=form, user=u, resident_options=[(r.id, r.full_name) for r in _residents()], roles=_assignable_roles())


@bp.route("/auditoria")
@permission_required("audit.view")
def audit_log():
    q = (request.args.get("q") or "").strip()[:40]
    action = (request.args.get("action") or "").strip()[:40]
    d_from, d_to = parse_date_arg(request.args.get("from")), parse_date_arg(request.args.get("to"))
    stmt = select(AuditLog).order_by(AuditLog.id.desc())
    if q:
        stmt = stmt.where(AuditLog.username.ilike(f"%{q}%") | AuditLog.entity_id.ilike(f"%{q}%"))
    if action:
        stmt = stmt.where(AuditLog.action.startswith(action))
    start, end = range_bounds(d_from, d_to)
    if start:
        stmt = stmt.where(AuditLog.at >= start)
    if end:
        stmt = stmt.where(AuditLog.at < end)
    page = paginate(stmt, request.args.get("page", 1, type=int), 40)
    return render_template("admin/audit.html", page=page, q=q, action=action, d_from=request.args.get("from", ""),
                           d_to=request.args.get("to", ""))


@bp.route("/respaldos", methods=["GET", "POST"])
@permission_required("system.admin")
def backups():
    if request.method == "POST":
        try:
            path = bk.create_backup()
            audit.log("system.backup", "backup", path.name)
            db.session.commit()
            flash(f"Copia de seguridad creada: {path.name}", "success")
        except BusinessError as e:
            flash(str(e), "danger")
        return redirect(url_for("admin.backups"))
    files = [(p.name, p.stat().st_size, p.stat().st_mtime) for p in bk.list_backups()]
    return render_template("admin/backups.html", files=files)


@bp.route("/respaldos/<name>")
@permission_required("system.admin")
def backup_download(name):
    path = next((p for p in bk.list_backups() if p.name == name), None)  # lista blanca: evita path traversal
    if not path:
        return redirect(url_for("admin.backups"))
    audit.log("system.backup_download", "backup", name)
    db.session.commit()
    return send_file(path, as_attachment=True, download_name=name)
