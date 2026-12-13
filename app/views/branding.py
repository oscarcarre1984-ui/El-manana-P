"""Logo y tema (CSS) dinámicos. Se sirven desde rutas propias porque la CSP no admite estilos en línea."""
from flask import Blueprint, Response, abort, send_file

from ..services import settings as cfg

bp = Blueprint("branding", __name__)


@bp.route("/branding/logo.png")
def logo():
    path = cfg.logo_path()
    if not path:
        abort(404)
    resp = send_file(path, mimetype="image/png", max_age=0)
    resp.headers["Cache-Control"] = "public, max-age=3600"  # la URL lleva ?v=<versión> y cambia al subir un logo nuevo
    return resp


@bp.route("/branding/theme.css")
def theme():
    resp = Response(cfg.theme_css(), mimetype="text/css")
    resp.headers["Cache-Control"] = "no-cache"
    return resp
