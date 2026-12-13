from datetime import timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import select
from werkzeug.security import generate_password_hash

from ..extensions import db
from ..models import User
from ..security import home_for, is_safe_next, validate_password_strength
from ..services import audit
from ..utils import utcnow

bp = Blueprint("auth", __name__)

# Hash ficticio para igualar el tiempo de respuesta cuando el usuario no existe
_DUMMY = User(password_hash=generate_password_hash("dummy-password-for-timing"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()[:40]
        password = request.form.get("password") or ""
        user = db.session.scalar(select(User).where(User.username == username))
        generic = "Usuario o contraseña incorrectos."
        if user and user.is_locked:
            audit.log("auth.locked", "user", user.id, username=user.username, user_id=user.id)
            db.session.commit()
            flash("Cuenta bloqueada temporalmente por intentos fallidos. Intente más tarde.", "danger")
        elif user and user.active and user.check_password(password):
            user.failed_logins, user.locked_until, user.last_login_at = 0, None, utcnow()
            audit.log("auth.login", "user", user.id, username=user.username, user_id=user.id)
            db.session.commit()
            session.clear()
            login_user(user)
            session.permanent = True
            nxt = request.args.get("next")
            if user.must_change_password:
                return redirect(url_for("auth.change_password"))
            return redirect(nxt if is_safe_next(nxt) else home_for(user))
        else:
            if user:
                user.failed_logins += 1
                if user.failed_logins >= current_app.config["MAX_FAILED_LOGINS"]:
                    user.locked_until = utcnow() + timedelta(minutes=current_app.config["LOCKOUT_MINUTES"])
                    user.failed_logins = 0
            else:
                _DUMMY.check_password(password)
            audit.log("auth.failed", "user", user.id if user else None, {"username": username},
                      username=user.username if user else (username or "desconocido"))
            db.session.commit()
            flash(generic, "danger")
    return render_template("auth/login.html")


@bp.post("/logout")
@login_required
def logout():
    audit.log("auth.logout", "user", current_user.id)
    db.session.commit()
    logout_user()
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/cuenta/contrasena", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        err = None
        if not current_user.check_password(current_pw):
            err = "La contraseña actual no es correcta."
        elif new_pw != confirm:
            err = "La confirmación no coincide."
        elif new_pw == current_pw:
            err = "La nueva contraseña debe ser diferente de la actual."
        else:
            err = validate_password_strength(new_pw)
        if err:
            flash(err, "danger")
        else:
            current_user.set_password(new_pw)
            current_user.must_change_password = False
            audit.log("auth.password_change", "user", current_user.id)
            db.session.commit()
            flash("Contraseña actualizada.", "success")
            return redirect(home_for(current_user))
    return render_template("auth/change_password.html")
