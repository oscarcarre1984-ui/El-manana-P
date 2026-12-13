import json

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import Tariff, TariffHistory
from ..security import permission_required
from ..services import audit
from ..services.tariffs import liquidate
from ..utils import BusinessError, Form, to_utc, utcnow

bp = Blueprint("tariffs", __name__, url_prefix="/tarifas")

KINDS = {"resident": "Residente", "visitor": "Visitante", "all": "Todos", "monthly": "Mensualidad (parqueadero privado)"}


def _parse(form: Form) -> dict:
    d = dict(
        name=form.text("name", "El nombre", required=True, max_len=80),
        kind=form.choice("kind", "El tipo de usuario", KINDS),
        vehicle_type=form.choice("vehicle_type", "El tipo de vehículo", C.VEHICLE_TYPES, required=False),
        hourly_rate=form.integer("hourly_rate", "La tarifa por hora", False, 0, 10_000_000, default=0),
        fraction_minutes=form.integer("fraction_minutes", "Los minutos de fracción", False, 1, 59),
        fraction_rate=form.integer("fraction_rate", "La tarifa por fracción", False, 0, 10_000_000),
        daily_rate=form.integer("daily_rate", "La tarifa por día", False, 0, 100_000_000),
        night_start=form.time("night_start", "La hora de inicio nocturno"),
        night_end=form.time("night_end", "La hora de fin nocturno"),
        night_hourly_rate=form.integer("night_hourly_rate", "La tarifa nocturna", False, 0, 10_000_000),
        grace_minutes=form.integer("grace_minutes", "El tiempo de gracia", False, 0, 720, default=0),
        max_charge=form.integer("max_charge", "El tope máximo", False, 0, 100_000_000),
        valid_from=form.date("valid_from", "La fecha inicial"), valid_to=form.date("valid_to", "La fecha final"),
        priority=form.integer("priority", "La prioridad", False, 0, 1000, default=0),
        monthly_rate=form.integer("monthly_rate", "El valor mensual", False, 0, 100_000_000),
        due_day=form.integer("due_day", "El día de vencimiento", False, 1, 28),
        active=form.flag("active"))
    if form.ok and d["kind"] == "monthly":
        if not d["monthly_rate"]:
            form.error("monthly_rate", "Defina el valor mensual.")
        d["hourly_rate"] = d["hourly_rate"] or 0
    elif form.ok:
        d["monthly_rate"] = d["due_day"] = None
    if form.ok and d["kind"] != "monthly":
        if bool(d["fraction_minutes"]) != bool(d["fraction_rate"] is not None):
            form.error("fraction_rate", "Defina juntos los minutos y el valor de la fracción.")
        if d["fraction_rate"] is not None and d["fraction_rate"] > d["hourly_rate"] > 0:
            form.error("fraction_rate", "La fracción no puede costar más que la hora.")
        night = [d["night_start"], d["night_end"], d["night_hourly_rate"]]
        if any(x is not None for x in night) and not all(x is not None for x in night):
            form.error("night_start", "Complete inicio, fin y valor de la tarifa nocturna.")
        if d["valid_from"] and d["valid_to"] and d["valid_to"] < d["valid_from"]:
            form.error("valid_to", "La fecha final no puede ser anterior a la inicial.")
        if d["daily_rate"] and d["max_charge"] is not None and d["max_charge"] < d["daily_rate"]:
            pass  # permitido: el tope manda
    return d


@bp.route("/")
@permission_required("tariffs.view")
def index():
    tariffs = db.session.scalars(select(Tariff).order_by(Tariff.active.desc(), Tariff.kind, Tariff.priority.desc())).all()
    return render_template("tariffs/index.html", tariffs=tariffs, KINDS=KINDS)


@bp.route("/nueva", methods=["GET", "POST"])
@permission_required("tariffs.manage")
def create():
    form = Form(request.form if request.method == "POST" else {"active": "1", "kind": "visitor", "grace_minutes": "10"})
    if request.method == "POST":
        data = _parse(form)
        if form.ok:
            t = Tariff(**data)
            db.session.add(t)
            db.session.flush()
            _record_history(t, "create", {k: [None, v] for k, v in t.snapshot().items()})
            audit.log("tariff.create", "tariff", t.id, {"name": t.name})
            db.session.commit()
            flash("Tarifa creada.", "success")
            return redirect(url_for("tariffs.index"))
    return render_template("tariffs/form.html", form=form, tariff=None, KINDS=KINDS)


def _record_history(t: Tariff, change_type: str, changes: dict):
    version = len(t.history) + 1
    db.session.add(TariffHistory(
        tariff_id=t.id, version=version, change_type=change_type, changed_by=current_user.username,
        changes=json.dumps(changes, ensure_ascii=False), snapshot=json.dumps(t.snapshot(), ensure_ascii=False)))


@bp.route("/<int:tariff_id>/editar", methods=["GET", "POST"])
@permission_required("tariffs.manage")
def edit(tariff_id):
    t = db.get_or_404(Tariff, tariff_id)
    snap = t.snapshot()
    initial = {k: ("" if v is None else v) for k, v in snap.items()}
    initial["active"] = "1" if t.active else ""
    for k in ("night_start", "night_end"):
        initial[k] = initial[k][:5] if initial[k] else ""
    form = Form(request.form if request.method == "POST" else {k: str(v) for k, v in initial.items()})
    if request.method == "POST":
        data = _parse(form)
        if form.ok:
            before = t.snapshot()
            for k, v in data.items():
                setattr(t, k, v)
            changes = audit.diff(before, t.snapshot())
            if changes:
                _record_history(t, "update", changes)
                audit.log("tariff.update", "tariff", t.id, changes)
                db.session.commit()
                flash("Tarifa actualizada. Aplica a las salidas registradas desde ahora; los cobros ya generados no cambian.",
                      "success")
            else:
                flash("No hubo cambios.", "info")
            return redirect(url_for("tariffs.index"))
    return render_template("tariffs/form.html", form=form, tariff=t, KINDS=KINDS)


@bp.route("/<int:tariff_id>/historial")
@permission_required("tariffs.view")
def history(tariff_id):
    t = db.get_or_404(Tariff, tariff_id)
    return render_template("tariffs/history.html", t=t)


@bp.route("/simulador", methods=["GET", "POST"])
@permission_required("tariffs.view")
def simulator():
    result, err = None, None
    form = Form(request.form)
    if request.method == "POST":
        from datetime import datetime
        kind = form.choice("kind", "El tipo de usuario", C.KINDS)
        vt = form.choice("vehicle_type", "El tipo de vehículo", C.VEHICLE_TYPES)
        d_in, t_in = form.date("entry_date", "La fecha de entrada", True), form.time("entry_time", "La hora de entrada", True)
        d_out, t_out = form.date("exit_date", "La fecha de salida", True), form.time("exit_time", "La hora de salida", True)
        if form.ok:
            try:
                result = liquidate(to_utc(datetime.combine(d_in, t_in)), to_utc(datetime.combine(d_out, t_out)), kind, vt)
            except BusinessError as e:
                err = str(e)
    return render_template("tariffs/simulator.html", form=form, result=result, err=err)
