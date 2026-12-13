"""Control de acceso por rol."""
from functools import wraps
from urllib.parse import urljoin, urlparse

from flask import abort, flash, redirect, request, url_for
from flask_login import current_user

from . import constants as C


def permission_required(permission: str):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
            if current_user.must_change_password and request.endpoint not in ("auth.change_password", "auth.logout"):
                flash("Debe cambiar su contraseña antes de continuar.", "warning")
                return redirect(url_for("auth.change_password"))
            if not current_user.can(permission):
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return deco


def is_safe_next(target: str | None) -> bool:
    if not target:
        return False
    ref, test = urlparse(request.host_url), urlparse(urljoin(request.host_url, target))
    return test.scheme in ("http", "https") and ref.netloc == test.netloc and target.startswith("/")


def home_for(user) -> str:
    if user.role == C.ROLE_SUPER:
        return url_for("super.home")
    if user.role == C.ROLE_RESIDENT:
        return url_for("portal.home")
    if user.role == C.ROLE_GUARD:
        return url_for("access.console")
    return url_for("main.dashboard")


def validate_password_strength(pw: str) -> str | None:
    if len(pw) < 10:
        return "La contraseña debe tener al menos 10 caracteres."
    if not (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)):
        return "La contraseña debe combinar mayúsculas, minúsculas y números."
    return None
