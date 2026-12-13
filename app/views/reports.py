from io import BytesIO

from flask import Blueprint, abort, render_template, request, send_file
from flask_login import current_user
from sqlalchemy import select

from ..extensions import db
from ..models import Resident
from ..security import permission_required
from ..services import audit, reports
from ..utils import normalize_plate, parse_date_arg

bp = Blueprint("reports", __name__, url_prefix="/reportes")


def _params():
    return dict(d_from=parse_date_arg(request.args.get("from")), d_to=parse_date_arg(request.args.get("to")),
                plate=normalize_plate(request.args.get("plate")) or None)


def _allowed(key):
    """Actividad de usuarios solo para quienes pueden ver auditoría."""
    if key not in reports.REPORTS:
        abort(404)
    if key == "activity" and not current_user.can("audit.view"):
        abort(403)


@bp.route("/")
@permission_required("reports.view")
def index():
    items = [(k, v[0], v[2]) for k, v in reports.REPORTS.items() if k != "activity" or current_user.can("audit.view")]
    return render_template("reports/index.html", items=items)


@bp.route("/<key>")
@permission_required("reports.view")
def view(key):
    _allowed(key)
    p = _params()
    rep = reports.build(key, **p)
    shown = rep.rows[:500]
    return render_template("reports/view.html", rep=rep, rows=shown, truncated=len(rep.rows) > 500, key=key,
                           filters=reports.REPORTS[key][2], d_from=request.args.get("from", ""),
                           d_to=request.args.get("to", ""), plate=request.args.get("plate", ""),
                           qs=request.query_string.decode())


@bp.route("/<key>/descargar.<fmt>")
@permission_required("reports.view")
def download(key, fmt):
    _allowed(key)
    if fmt not in ("xlsx", "pdf"):
        abort(404)
    p = _params()
    rep = reports.build(key, **p)
    sub = ""
    if p["d_from"] or p["d_to"]:
        sub = f"| Período: {p['d_from'] or '…'} a {p['d_to'] or '…'}"
    audit.log("report.export", "report", key, {"format": fmt, "filters": {k: str(v) for k, v in p.items() if v}})
    from ..extensions import db
    db.session.commit()
    if fmt == "xlsx":
        data, mime = reports.to_excel(rep, sub), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        data, mime = reports.to_pdf(rep, sub), "application/pdf"
    return send_file(BytesIO(data), mimetype=mime, download_name=f"{key}.{fmt}", as_attachment=True)
