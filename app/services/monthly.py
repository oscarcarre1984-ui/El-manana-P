"""Mensualidades de parqueaderos privados.

Un parqueadero privado asignado a un residente se paga cada mes con un cobro de tipo "monthly". El uso diario de ese
parqueadero por el residente queda cubierto por la mensualidad (no genera cobro por tiempo).
"""
import json
import re
from calendar import monthrange
from datetime import date, datetime

from sqlalchemy import select

from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace, Tariff, next_sequence
from ..utils import BusinessError, local_today, utcnow
from . import audit

MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]
PERIOD_RE = re.compile(r"^(20\d\d)-(0[1-9]|1[0-2])$")
DEFAULT_DUE_DAY = 10


def current_period() -> str:
    t = local_today()
    return f"{t.year}-{t.month:02d}"


def parse_period(value: str | None) -> tuple[int, int]:
    m = PERIOD_RE.match(value or "")
    if not m:
        raise BusinessError("El periodo debe tener formato AAAA-MM.")
    return int(m.group(1)), int(m.group(2))


def period_label(period: str) -> str:
    y, m = parse_period(period)
    return f"{MONTHS[m - 1].capitalize()} {y}"


def covered_by_monthly(sess: AccessSession) -> bool:
    """El residente usa su propio parqueadero privado: ya paga mensualidad."""
    return bool(sess.kind == "resident" and sess.space and sess.space.category == "private"
                and sess.resident_id in {v.resident_id for v in sess.space.assigned_vehicles})


def monthly_tariff(vehicle_type: str | None, on_date: date) -> Tariff | None:
    best, best_key = None, None
    for t in db.session.scalars(select(Tariff).where(Tariff.active.is_(True), Tariff.kind == "monthly")):
        if t.vehicle_type and t.vehicle_type != vehicle_type:
            continue
        if t.valid_from and on_date < t.valid_from or t.valid_to and on_date > t.valid_to:
            continue
        key = (t.priority, 1 if t.vehicle_type else 0, t.id)
        if best_key is None or key > best_key:
            best, best_key = t, key
    return best


def due_date_for_period(period: str, tariff: Tariff) -> date:
    y, m = parse_period(period)
    day = min(tariff.due_day or DEFAULT_DUE_DAY, monthrange(y, m)[1])
    return date(y, m, day)


def plan(period: str) -> list[dict]:
    """Qué se cobraría: una fila por (residente, parqueadero privado) con vehículos activos asignados."""
    parse_period(period)
    rows = []
    spaces = db.session.scalars(select(ParkingSpace).where(ParkingSpace.category == "private").order_by(
        ParkingSpace.code)).all()
    on_date = date(*parse_period(period), 1)
    for s in spaces:
        by_resident: dict[int, list] = {}
        for v in s.assigned_vehicles:
            if v.is_active and v.resident.is_active:
                by_resident.setdefault(v.resident_id, []).append(v)
        for rid, vehicles in by_resident.items():
            vehicles.sort(key=lambda v: v.plate)
            tariff = monthly_tariff(vehicles[0].vehicle_type, on_date)
            existing = db.session.scalar(select(Charge).where(
                Charge.kind == "monthly", Charge.period == period, Charge.space_id == s.id,
                Charge.resident_id == rid, Charge.status != "void"))
            rows.append({"space": s, "resident": vehicles[0].resident, "vehicles": vehicles, "tariff": tariff,
                         "charge": existing, "amount": tariff.monthly_rate if tariff else None})
    return rows


def generate(period: str, *, user=None, now: datetime | None = None) -> dict:
    """Crea las mensualidades faltantes del periodo. Idempotente."""
    username = user.username if user else "sistema"
    created = skipped = no_tariff = 0
    for row in plan(period):
        if row["charge"]:
            skipped += 1
            continue
        t = row["tariff"]
        if not t or not t.monthly_rate:
            no_tariff += 1
            continue
        vehicles, s = row["vehicles"], row["space"]
        plates = ", ".join(v.plate for v in vehicles)
        db.session.add(Charge(
            number=f"COB-{next_sequence('charge'):06d}", kind="monthly", period=period, space_id=s.id,
            resident_id=row["resident"].id, vehicle_id=vehicles[0].id, plate=vehicles[0].plate,
            concept=f"Mensualidad parqueadero {s.code} – {period_label(period)} ({plates})",
            amount=t.monthly_rate, tariff_id=t.id, status="pending", due_date=due_date_for_period(period, t),
            breakdown=json.dumps({"tariff": t.name, "monthly_rate": t.monthly_rate, "period": period,
                                  "space": s.code}, ensure_ascii=False),
            created_at=now or utcnow()))
        created += 1
    audit.log("monthly.generate", "charge", period, {"period": period, "created": created, "skipped": skipped,
                                                     "no_tariff": no_tariff}, username=username)
    db.session.commit()
    return {"created": created, "skipped": skipped, "no_tariff": no_tariff}


def overdue_for_resident(resident_id: int | None) -> list[Charge]:
    if not resident_id:
        return []
    rows = db.session.scalars(select(Charge).where(
        Charge.resident_id == resident_id, Charge.kind == "monthly", Charge.status == "pending")).all()
    return [c for c in rows if c.display_status == "overdue"]
