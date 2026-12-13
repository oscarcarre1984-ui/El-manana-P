from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, ParkingSpace, Vehicle
from ..security import permission_required
from ..services import audit
from ..utils import Form

bp = Blueprint("spaces", __name__, url_prefix="/parqueaderos")


def _parse(form: Form):
    return dict(
        code=form.text("code", "El código", required=True, max_len=20, upper=True, pattern=r"[A-Z0-9][A-Z0-9 _-]*",
                       msg="El código solo admite letras, números, espacios y guiones."),
        location=form.text("location", "La ubicación", required=True, max_len=80),
        space_type=form.choice("space_type", "El tipo", C.SPACE_TYPES),
        category=form.choice("category", "La categoría", C.SPACE_CATEGORIES),
        status=form.choice("status", "El estado", {k: v for k, v in C.SPACE_STATUS.items() if k != "occupied"},
                           default="available"),
        notes=form.text("notes", "Las observaciones", max_len=200))


@bp.route("/")
@permission_required("spaces.view")
def board():
    """Tablero visual en tiempo real."""
    cat = request.args.get("category", "")
    spaces = db.session.scalars(select(ParkingSpace).order_by(ParkingSpace.location, ParkingSpace.code)).all()
    open_sessions = {s.space_id: s for s in db.session.scalars(
        select(AccessSession).where(AccessSession.exit_at.is_(None), AccessSession.space_id.is_not(None)))}
    cards, counts = [], {"available": 0, "occupied": 0, "reserved": 0, "out_of_service": 0}
    for s in spaces:
        sess = open_sessions.get(s.id)
        status = "occupied" if sess else s.status
        counts[status] += 1
        if cat and s.category != cat:
            continue
        cards.append({"space": s, "status": status, "session": sess})
    return render_template("spaces/board.html", cards=cards, counts=counts, cat=cat)


@bp.route("/inventario")
@permission_required("spaces.manage")
def inventory():
    q = (request.args.get("q") or "").strip()[:30]
    stmt = select(ParkingSpace).order_by(ParkingSpace.code)
    if q:
        stmt = stmt.where(ParkingSpace.code.ilike(f"%{q}%") | ParkingSpace.location.ilike(f"%{q}%"))
    return render_template("spaces/inventory.html", spaces=db.session.scalars(stmt).all(), q=q)


@bp.route("/nuevo", methods=["GET", "POST"])
@permission_required("spaces.manage")
def create():
    form = Form(request.form)
    if request.method == "POST":
        data = _parse(form)
        if form.ok and db.session.scalar(select(ParkingSpace).where(ParkingSpace.code == data["code"])):
            form.error("code", "Ya existe un parqueadero con ese código.")
        if form.ok:
            s = ParkingSpace(**data)
            db.session.add(s)
            db.session.flush()
            audit.log("space.create", "space", s.id, {"code": s.code, "category": s.category})
            db.session.commit()
            flash("Parqueadero creado.", "success")
            return redirect(url_for("spaces.inventory"))
    return render_template("spaces/form.html", form=form, space=None)


@bp.route("/<int:space_id>/editar", methods=["GET", "POST"])
@permission_required("spaces.manage")
def edit(space_id):
    s = db.get_or_404(ParkingSpace, space_id)
    form = Form(request.form if request.method == "POST" else {
        "code": s.code, "location": s.location, "space_type": s.space_type, "category": s.category,
        "status": s.status, "notes": s.notes or ""})
    if request.method == "POST":
        data = _parse(form)
        if form.ok and data["code"] != s.code and db.session.scalar(
                select(ParkingSpace).where(ParkingSpace.code == data["code"])):
            form.error("code", "Ya existe un parqueadero con ese código.")
        if form.ok and s.open_session and data["status"] == "out_of_service":
            form.error("status", "No puede dejarlo fuera de servicio mientras hay un vehículo dentro.")
        if form.ok and data["category"] == "visitor" and s.assigned_vehicles:
            form.error("category", "Tiene vehículos asignados; quite la asignación antes de convertirlo en de visitantes.")
        if form.ok:
            before = {k: getattr(s, k) for k in data}
            for k, v in data.items():
                setattr(s, k, v)
            audit.log("space.update", "space", s.id, audit.diff(before, data))
            db.session.commit()
            flash("Parqueadero actualizado.", "success")
            return redirect(url_for("spaces.inventory"))
    return render_template("spaces/form.html", form=form, space=s)


@bp.route("/<int:space_id>/asignar", methods=["GET", "POST"])
@permission_required("spaces.manage")
def assign(space_id):
    s = db.get_or_404(ParkingSpace, space_id)
    if s.category == "visitor":
        flash("Los parqueaderos de visitantes se asignan al registrar el ingreso.", "warning")
        return redirect(url_for("spaces.inventory"))
    if request.method == "POST":
        ids = {int(x) for x in request.form.getlist("vehicle_id") if x.isdigit()}
        vehicles = db.session.scalars(select(Vehicle).where(Vehicle.id.in_(ids))).all() if ids else []
        bad = [v.plate for v in vehicles if s.space_type not in C.SPACE_FITS.get(v.vehicle_type, set())]
        if bad:
            flash(f"El parqueadero no es apto para: {', '.join(bad)}.", "danger")
        elif s.status == "out_of_service":
            flash("El parqueadero está fuera de servicio.", "danger")
        else:
            current = {v.id for v in s.assigned_vehicles}
            for v in s.assigned_vehicles:
                if v.id not in ids:
                    v.space_id = None
            for v in vehicles:
                v.space_id = s.id
            audit.log("space.assign", "space", s.id, {"plates": [v.plate for v in vehicles], "before": sorted(current)})
            db.session.commit()
            flash("Asignación actualizada.", "success")
            return redirect(url_for("spaces.inventory"))
    vehicles = db.session.scalars(select(Vehicle).where(Vehicle.status == "active").order_by(Vehicle.plate)).all()
    return render_template("spaces/assign.html", s=s, vehicles=vehicles)
