from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import or_, select

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, ParkingSpace, Resident, Vehicle
from ..security import permission_required
from ..services import audit
from ..utils import BusinessError, Form, paginate

bp = Blueprint("residents", __name__, url_prefix="/residentes")


def _parse_resident(form: Form):
    return dict(
        full_name=form.text("full_name", "El nombre", required=True, max_len=120, min_len=3),
        unit=form.text("unit", "El apartamento o casa", required=True, max_len=20),
        tower=form.text("tower", "La torre o bloque", max_len=20) or "",
        phone=form.phone("phone", "El teléfono"), email=form.email("email", "El correo"),
        status=form.choice("status", "El estado", C.REGISTRY_STATUS, default="active"))


@bp.route("/")
@permission_required("residents.view")
def index():
    q = (request.args.get("q") or "").strip()[:60]
    status = request.args.get("status", "")
    stmt = select(Resident).order_by(Resident.tower, Resident.unit, Resident.full_name)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Resident.full_name.ilike(like), Resident.unit.ilike(like), Resident.tower.ilike(like),
                              Resident.id.in_(select(Vehicle.resident_id).where(Vehicle.plate.ilike(like.upper())))))
    if status in C.REGISTRY_STATUS:
        stmt = stmt.where(Resident.status == status)
    page = paginate(stmt, request.args.get("page", 1, type=int))
    return render_template("residents/index.html", page=page, q=q, status=status)


@bp.route("/nuevo", methods=["GET", "POST"])
@permission_required("residents.manage")
def create():
    form = Form(request.form)
    if request.method == "POST":
        data = _parse_resident(form)
        if form.ok:
            dup = db.session.scalar(select(Resident).where(
                Resident.tower == data["tower"], Resident.unit == data["unit"], Resident.full_name == data["full_name"]))
            if dup:
                form.error("full_name", "Ya existe un residente con ese nombre en la misma unidad.")
        if form.ok:
            r = Resident(**data)
            db.session.add(r)
            db.session.flush()
            audit.log("resident.create", "resident", r.id, {"name": r.full_name, "unit": r.location})
            db.session.commit()
            flash("Residente registrado.", "success")
            return redirect(url_for("residents.detail", resident_id=r.id))
    return render_template("residents/form.html", form=form, resident=None)


@bp.route("/<int:resident_id>")
@permission_required("residents.view")
def detail(resident_id):
    r = db.get_or_404(Resident, resident_id)
    spaces = db.session.scalars(select(ParkingSpace).where(ParkingSpace.status != "out_of_service").order_by(
        ParkingSpace.code)).all()
    sessions = db.session.scalars(select(AccessSession).where(AccessSession.resident_id == r.id).order_by(
        AccessSession.entry_at.desc()).limit(10)).all()
    return render_template("residents/detail.html", r=r, spaces=spaces, sessions=sessions, vform=Form())


@bp.route("/<int:resident_id>/editar", methods=["GET", "POST"])
@permission_required("residents.manage")
def edit(resident_id):
    r = db.get_or_404(Resident, resident_id)
    form = Form(request.form if request.method == "POST" else {
        "full_name": r.full_name, "unit": r.unit, "tower": r.tower, "phone": r.phone or "", "email": r.email or "",
        "status": r.status})
    if request.method == "POST":
        data = _parse_resident(form)
        if form.ok:
            before = {k: getattr(r, k) for k in data}
            for k, v in data.items():
                setattr(r, k, v)
            audit.log("resident.update", "resident", r.id, audit.diff(
                {k: v for k, v in before.items() if k not in ("phone", "email")},
                {k: v for k, v in data.items() if k not in ("phone", "email")}))
            db.session.commit()
            flash("Residente actualizado.", "success")
            return redirect(url_for("residents.detail", resident_id=r.id))
    return render_template("residents/form.html", form=form, resident=r)


def _parse_vehicle(form: Form):
    return dict(
        plate=form.plate(), vehicle_type=form.choice("vehicle_type", "El tipo de vehículo", C.VEHICLE_TYPES),
        brand=form.text("brand", "La marca", max_len=40), color=form.text("color", "El color", max_len=30),
        status=form.choice("status", "El estado", C.REGISTRY_STATUS, default="active"),
        space_id=form.ref_id("space_id", "El parqueadero"))


def _check_space_assignment(form: Form, data: dict, vehicle_id: int | None):
    sid = data["space_id"]
    if not sid or not form.ok:
        return
    space = db.session.get(ParkingSpace, sid)
    if not space:
        return form.error("space_id", "El parqueadero no existe.")
    if space.status == "out_of_service":
        return form.error("space_id", "El parqueadero está fuera de servicio.")
    if space.space_type not in C.SPACE_FITS.get(data["vehicle_type"], set()):
        return form.error("space_id", "El parqueadero no es apto para ese tipo de vehículo.")
    if space.category == "visitor":
        return form.error("space_id", "Un parqueadero de visitantes no se asigna a residentes.")


@bp.post("/<int:resident_id>/vehiculos")
@permission_required("residents.manage")
def add_vehicle(resident_id):
    r = db.get_or_404(Resident, resident_id)
    form = Form(request.form)
    data = _parse_vehicle(form)
    _check_space_assignment(form, data, None)
    if form.ok and db.session.scalar(select(Vehicle).where(Vehicle.plate == data["plate"])):
        form.error("plate", "La placa ya está registrada.")
    if form.ok and db.session.scalar(select(AccessSession).where(
            AccessSession.plate == data["plate"], AccessSession.exit_at.is_(None))):
        form.error("plate", "Esa placa tiene un ingreso abierto como visitante; registre primero su salida.")
    if not form.ok:
        for msg in form.errors.values():
            flash(msg, "danger")
        return redirect(url_for("residents.detail", resident_id=r.id))
    v = Vehicle(resident_id=r.id, **data)
    db.session.add(v)
    db.session.flush()
    audit.log("vehicle.create", "vehicle", v.id, {"plate": v.plate, "resident": r.full_name, "space_id": v.space_id})
    db.session.commit()
    flash(f"Vehículo {v.plate} registrado.", "success")
    return redirect(url_for("residents.detail", resident_id=r.id))


@bp.route("/vehiculos/<int:vehicle_id>/editar", methods=["GET", "POST"])
@permission_required("residents.manage")
def edit_vehicle(vehicle_id):
    v = db.get_or_404(Vehicle, vehicle_id)
    form = Form(request.form if request.method == "POST" else {
        "plate": v.plate, "vehicle_type": v.vehicle_type, "brand": v.brand or "", "color": v.color or "",
        "status": v.status, "space_id": v.space_id or ""})
    if request.method == "POST":
        data = _parse_vehicle(form)
        _check_space_assignment(form, data, v.id)
        if form.ok and data["plate"] != v.plate:
            if db.session.scalar(select(Vehicle).where(Vehicle.plate == data["plate"])):
                form.error("plate", "La placa ya está registrada.")
            elif db.session.scalar(select(AccessSession).where(AccessSession.plate == v.plate,
                                                               AccessSession.exit_at.is_(None))):
                form.error("plate", "No puede cambiar la placa mientras el vehículo esté dentro del conjunto.")
        if form.ok:
            before = {k: getattr(v, k) for k in data}
            for k, val in data.items():
                setattr(v, k, val)
            audit.log("vehicle.update", "vehicle", v.id, audit.diff(before, data))
            db.session.commit()
            flash("Vehículo actualizado.", "success")
            return redirect(url_for("residents.detail", resident_id=v.resident_id))
    spaces = db.session.scalars(select(ParkingSpace).where(ParkingSpace.category != "visitor").order_by(
        ParkingSpace.code)).all()
    return render_template("residents/vehicle_form.html", form=form, v=v, space_options=[(s.id, s.code) for s in spaces])
