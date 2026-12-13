"""Operación de accesos: entradas, salidas y asignación de parqueaderos."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import constants as C
from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace, Resident, Vehicle, due_date_for, next_sequence
from ..utils import BusinessError, PLATE_RE, fmt_dt, fmt_minutes, normalize_plate, to_local, utcnow
from . import audit
from .monthly import covered_by_monthly, overdue_for_resident
from .tariffs import Liquidation, liquidate

VISITOR_DUE_DAYS = 0
RESIDENT_DUE_DAYS = 5


def open_session_for(plate: str) -> AccessSession | None:
    return db.session.scalar(select(AccessSession).where(AccessSession.plate == plate, AccessSession.exit_at.is_(None)))


def lookup_plate(raw_plate: str) -> dict:
    """Información rápida de una placa para la consola del vigilante."""
    plate = normalize_plate(raw_plate)
    info = {"plate": plate, "valid": bool(PLATE_RE.match(plate)), "registered": False, "open_session_id": None}
    if not info["valid"]:
        return info
    sess = open_session_for(plate)
    if sess:
        info.update(open_session_id=sess.id, entry_at=fmt_dt(sess.entry_at), kind=sess.kind,
                    space=sess.space.code if sess.space else None)
    v = db.session.scalar(select(Vehicle).where(Vehicle.plate == plate))
    if v:
        info.update(registered=True, vehicle_type=v.vehicle_type, type_label=v.type_label,
                    brand=" ".join(x for x in (v.brand, v.color) if x), resident=v.resident.full_name,
                    location=v.resident.location, active=v.is_active and v.resident.is_active,
                    assigned_space=v.space.code if v.space else None)
    return info


# --------------------------------------------------------------------------- asignación de espacios
def _occupied_ids() -> set[int]:
    return set(db.session.scalars(
        select(AccessSession.space_id).where(AccessSession.exit_at.is_(None), AccessSession.space_id.is_not(None))))


def space_block_reason(space: ParkingSpace, kind: str, vehicle_type: str, vehicle: Vehicle | None,
                       occupied: set[int]) -> str | None:
    """Devuelve el motivo por el que el espacio NO se puede usar, o None si es utilizable."""
    if space.id in occupied:
        return f"El parqueadero {space.code} está ocupado."
    if space.status == "out_of_service":
        return f"El parqueadero {space.code} está fuera de servicio."
    if vehicle_type not in C.SPACE_FITS or space.space_type not in C.SPACE_FITS[vehicle_type]:
        return f"El parqueadero {space.code} ({space.type_label}) no es apto para este tipo de vehículo."
    if kind == "visitor":
        if space.category != "visitor":
            return f"El parqueadero {space.code} no es de visitantes."
        if space.status != "available":
            return f"El parqueadero {space.code} no está disponible ({C.SPACE_STATUS[space.status].lower()})."
        return None
    owner_ids = {v.resident_id for v in space.assigned_vehicles}
    if vehicle and vehicle.resident_id in owner_ids:
        return None  # espacio asignado a su residente (aunque esté "reservado")
    if space.category == "communal" and space.status == "available":
        return None
    if space.status == "reserved":
        return f"El parqueadero {space.code} está reservado para otro residente."
    return f"El parqueadero {space.code} no está asignado a este residente."


def _auto_space(kind: str, vehicle_type: str, vehicle: Vehicle | None, occupied: set[int]) -> ParkingSpace | None:
    spaces = db.session.scalars(select(ParkingSpace).order_by(ParkingSpace.code)).all()

    def rank(s: ParkingSpace):
        mine = bool(vehicle and s in [x.space for x in vehicle.resident.vehicles if x.space])
        exact = s.space_type == vehicle_type or (vehicle_type == "car" and s.space_type == "car")
        return (not (vehicle and vehicle.space_id == s.id), not mine, not exact, s.code)

    ok = [s for s in spaces if space_block_reason(s, kind, vehicle_type, vehicle, occupied) is None]
    return min(ok, key=rank) if ok else None


# --------------------------------------------------------------------------- entrada
def register_entry(raw_plate: str, *, user, kind: str | None = None, vehicle_type: str | None = None,
                   space_id: int | None = None, visitor_name: str | None = None, host_resident_id: int | None = None,
                   notes: str | None = None, source: str = "manual", now: datetime | None = None) -> AccessSession:
    plate = normalize_plate(raw_plate)
    if not PLATE_RE.match(plate):
        raise BusinessError("La placa debe tener entre 3 y 10 letras o números.")
    now = now or utcnow()
    username = user if isinstance(user, str) else user.username

    existing = open_session_for(plate)
    if existing:
        raise BusinessError(
            f"El vehículo {plate} ya tiene un ingreso abierto desde {fmt_dt(existing.entry_at)}. "
            "Registre primero su salida.")

    vehicle = db.session.scalar(select(Vehicle).where(Vehicle.plate == plate))
    if vehicle:
        if not vehicle.is_active or not vehicle.resident.is_active:
            raise BusinessError(f"El vehículo {plate} o su residente están inactivos. Contacte a la administración.")
        if kind == "visitor":
            raise BusinessError(f"La placa {plate} pertenece a un residente registrado; no puede ingresar como visitante.")
        kind, vehicle_type, resident_id = "resident", vehicle.vehicle_type, vehicle.resident_id
    else:
        if kind == "resident":
            raise BusinessError(f"La placa {plate} no está registrada como vehículo de residente.")
        kind, resident_id = "visitor", None
        if vehicle_type not in C.VEHICLE_TYPES:
            raise BusinessError("Seleccione el tipo de vehículo.")
        if host_resident_id:
            host = db.session.get(Resident, host_resident_id)
            if not host or not host.is_active:
                raise BusinessError("El residente visitado no existe o está inactivo.")
            resident_id = host.id

    occupied = _occupied_ids()
    if space_id:
        space = db.session.get(ParkingSpace, space_id)
        if not space:
            raise BusinessError("El parqueadero seleccionado no existe.")
        reason = space_block_reason(space, kind, vehicle_type, vehicle, occupied)
        if reason:
            raise BusinessError(reason)
    else:
        space = _auto_space(kind, vehicle_type, vehicle, occupied)
        if not space:
            raise BusinessError("No hay parqueaderos disponibles para este tipo de vehículo.")

    sess = AccessSession(plate=plate, kind=kind, vehicle_type=vehicle_type, vehicle_id=vehicle.id if vehicle else None,
                         resident_id=resident_id, visitor_name=visitor_name if kind == "visitor" else None,
                         space_id=space.id, entry_at=now, entry_by=username, source=source, notes=notes)
    db.session.add(sess)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise BusinessError("Ya existe un ingreso abierto para esta placa o el parqueadero acaba de ser ocupado.")
    sess.overdue_monthly = len(overdue_for_resident(resident_id)) if kind == "resident" else 0
    audit.log("access.entry", "access_session", sess.id,
              {"plate": plate, "kind": kind, "space": space.code, "source": source}, username=username)
    db.session.commit()
    return sess


# --------------------------------------------------------------------------- salida
def quote_exit(sess: AccessSession, now: datetime | None = None) -> Liquidation:
    return liquidate(sess.entry_at, now or utcnow(), sess.kind, sess.vehicle_type)


def register_exit(sess: AccessSession, *, user, now: datetime | None = None, source: str = "manual"):
    """Cierra la sesión, calcula el tiempo y genera el cobro (si el valor es mayor que cero)."""
    username = user if isinstance(user, str) else user.username
    now = now or utcnow()
    if sess.exit_at is not None:
        raise BusinessError("Esta sesión ya tiene registrada la salida.")
    if covered_by_monthly(sess):  # parqueadero privado propio: se paga por mensualidad, no por tiempo
        minutes = max(0, int((now - sess.entry_at).total_seconds() // 60))
        liq = Liquidation(0, minutes, None, {"note": "Cubierto por la mensualidad del parqueadero privado"})
    else:
        liq = liquidate(sess.entry_at, now, sess.kind, sess.vehicle_type)

    sess.exit_at, sess.exit_by, sess.minutes = now, username, liq.minutes
    charge = None
    if liq.amount > 0:
        number = f"COB-{next_sequence('charge'):06d}"
        charge = Charge(
            number=number, session_id=sess.id, resident_id=sess.resident_id if sess.kind == "resident" else None,
            vehicle_id=sess.vehicle_id, plate=sess.plate, amount=liq.amount, tariff_id=liq.tariff.id,
            concept=f"Parqueadero {sess.plate} – {fmt_dt(sess.entry_at)} a {fmt_dt(now)} ({fmt_minutes(liq.minutes)})",
            breakdown=liq.as_json(), created_at=now, status="pending",
            due_date=due_date_for(now, VISITOR_DUE_DAYS if sess.kind == "visitor" else RESIDENT_DUE_DAYS))
        db.session.add(charge)
    audit.log("access.exit", "access_session", sess.id,
              {"plate": sess.plate, "minutes": liq.minutes, "amount": liq.amount,
               "charge": charge.number if charge else None, "source": source}, username=username)
    db.session.commit()
    return sess, charge, liq
