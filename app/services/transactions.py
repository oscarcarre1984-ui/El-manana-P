"""Correcciones de transacciones por el súper usuario (modificar, eliminar, borrar todo).

Garantías:
* Exige motivo (>= 10 caracteres) y reconfirmar la contraseña del súper usuario.
* Copia de seguridad automática antes de eliminar o borrar (SQLite).
* La bitácora de auditoría es de solo inserción: conserva el contenido anterior (before) de cada cambio.
* La cadena de integridad de pagos se recalcula, de modo que `verify_integrity()` sigue válida tras la corrección.
* Los borrados usan sentencias Core (las salvaguardas del ORM contra DELETE protegen al resto de usuarios).
"""
from datetime import datetime

from sqlalchemy import delete, select, update

from ..extensions import db
from ..models import AccessSession, Charge, Payment, PaymentIntent, Sequence
from ..utils import BusinessError, to_utc
from . import audit, backup
from . import firestore_sync as fs
from .tariffs import liquidate

WIPE_PHRASE = "BORRAR TODAS LAS TRANSACCIONES"


def _authorize(user, password: str, reason: str):
    if not user.check_password(password or ""):
        raise BusinessError("La contraseña del súper usuario no es correcta.")
    if len((reason or "").strip()) < 10:
        raise BusinessError("Indique el motivo con al menos 10 caracteres.")


def _safety_backup() -> str | None:
    try:
        return backup.create_backup().name
    except BusinessError:
        return None  # motor distinto de SQLite: el operador debe respaldar con pg_dump


def rechain_payments():
    """Recalcula prev_hash/record_hash de todos los pagos en orden."""
    prev = ""
    for p in db.session.scalars(select(Payment).order_by(Payment.id)):
        p.prev_hash = prev
        p.record_hash = p.compute_hash()
        prev = p.record_hash


def refresh_charge_status(charge: Charge):
    db.session.flush()
    db.session.refresh(charge)
    if charge.status == "void":
        return
    charge.status = "paid" if charge.paid_amount >= charge.amount else "pending"


def _snap(obj, fields) -> dict:
    return {f: (getattr(obj, f).isoformat() if hasattr(getattr(obj, f), "isoformat") else getattr(obj, f))
            for f in fields}


# --------------------------------------------------------------------------- modificar
PAYMENT_FIELDS = ("amount", "method", "reference", "paid_at", "status")
CHARGE_FIELDS = ("amount", "concept", "due_date", "status")
SESSION_FIELDS = ("entry_at", "exit_at", "plate", "notes")


def update_payment(payment_id: int, *, user, password, reason, amount: int, method: str, reference: str | None,
                   paid_at_local: datetime):
    _authorize(user, password, reason)
    p = db.session.get(Payment, payment_id)
    if not p:
        raise BusinessError("El pago no existe.")
    if method not in ("cash", "transfer", "electronic"):
        raise BusinessError("Medio de pago no válido.")
    if amount <= 0:
        raise BusinessError("El valor debe ser mayor que cero.")
    others = sum(x.amount for x in p.charge.payments if x.id != p.id and x.status == "valid")
    if p.status == "valid" and others + amount > p.charge.amount:
        raise BusinessError("El pago superaría el valor del cobro. Corrija primero el cobro.")
    before = _snap(p, PAYMENT_FIELDS)
    p.amount, p.method, p.reference, p.paid_at = amount, method, (reference or "").strip() or None, to_utc(paid_at_local)
    if p.reconciled:
        p.reconciled, p.reconciled_at, p.reconciled_by, p.reconciliation_ref = False, None, None, None
    rechain_payments()
    refresh_charge_status(p.charge)
    audit.log("super.payment.update", "payment", p.id,
              {"receipt": p.receipt_number, "reason": reason.strip(), "before": before,
               "after": _snap(p, PAYMENT_FIELDS)})
    db.session.commit()
    return p


def update_charge(charge_id: int, *, user, password, reason, amount: int, concept: str, due_date):
    _authorize(user, password, reason)
    c = db.session.get(Charge, charge_id)
    if not c:
        raise BusinessError("El cobro no existe.")
    if amount < 0:
        raise BusinessError("El valor no puede ser negativo.")
    if not (concept or "").strip():
        raise BusinessError("El concepto es obligatorio.")
    if amount < c.paid_amount:
        raise BusinessError("El nuevo valor es menor a lo ya pagado. Modifique o elimine primero los pagos.")
    before = _snap(c, CHARGE_FIELDS)
    c.amount, c.concept, c.due_date = amount, concept.strip()[:200], due_date
    refresh_charge_status(c)
    audit.log("super.charge.update", "charge", c.id, {"number": c.number, "reason": reason.strip(), "before": before,
                                                       "after": _snap(c, CHARGE_FIELDS)})
    db.session.commit()
    return c


def update_session(session_id: int, *, user, password, reason, entry_local: datetime, exit_local: datetime | None,
                   recalc: bool):
    _authorize(user, password, reason)
    s = db.session.get(AccessSession, session_id)
    if not s:
        raise BusinessError("El movimiento no existe.")
    entry, exit_ = to_utc(entry_local), (to_utc(exit_local) if exit_local else None)
    if exit_ and exit_ < entry:
        raise BusinessError("La salida no puede ser anterior a la entrada.")
    if s.exit_at is not None and exit_ is None:
        raise BusinessError("No se puede reabrir un movimiento cerrado: elimínelo y registre el ingreso de nuevo.")
    before = _snap(s, SESSION_FIELDS)
    s.entry_at, s.exit_at = entry, exit_
    s.minutes = int((exit_ - entry).total_seconds() // 60) if exit_ else None
    extra = {}
    if recalc and exit_ and s.charge and s.charge.kind == "usage":
        if s.charge.paid_amount:
            raise BusinessError("El cobro ya tiene pagos; modifique el cobro manualmente.")
        liq = liquidate(entry, exit_, s.kind, s.vehicle_type)
        extra = {"charge_before": s.charge.amount, "charge_after": liq.amount}
        if liq.amount == 0:
            raise BusinessError("El nuevo cálculo es $0: elimine el cobro desde la pantalla de cobros.")
        s.charge.amount, s.charge.breakdown, s.charge.tariff_id = liq.amount, liq.as_json(), liq.tariff.id
    audit.log("super.session.update", "access_session", s.id,
              {"plate": s.plate, "reason": reason.strip(), "before": before, "after": _snap(s, SESSION_FIELDS), **extra})
    db.session.commit()
    return s


# --------------------------------------------------------------------------- eliminar
def _delete_payments(ids: list[int]):
    if ids:
        db.session.execute(delete(Payment).where(Payment.id.in_(ids)))
        fs.track_delete(Payment, ids)


def delete_payment(payment_id: int, *, user, password, reason):
    _authorize(user, password, reason)
    p = db.session.get(Payment, payment_id)
    if not p:
        raise BusinessError("El pago no existe.")
    bk = _safety_backup()
    info = {"receipt": p.receipt_number, "charge": p.charge.number, "before": _snap(p, PAYMENT_FIELDS),
            "reason": reason.strip(), "backup": bk}
    charge = p.charge
    _delete_payments([p.id])
    db.session.expire_all()
    rechain_payments()
    refresh_charge_status(db.session.get(Charge, charge.id))
    audit.log("super.payment.delete", "payment", payment_id, info)
    db.session.commit()
    return bk


def delete_charge(charge_id: int, *, user, password, reason):
    _authorize(user, password, reason)
    c = db.session.get(Charge, charge_id)
    if not c:
        raise BusinessError("El cobro no existe.")
    bk = _safety_backup()
    pay_ids = [p.id for p in c.payments]
    info = {"number": c.number, "plate": c.plate, "before": _snap(c, CHARGE_FIELDS), "payments_deleted": len(pay_ids),
            "reason": reason.strip(), "backup": bk}
    _delete_payments(pay_ids)
    intent_ids = list(db.session.scalars(select(PaymentIntent.id).where(PaymentIntent.charge_id == c.id)))
    db.session.execute(delete(PaymentIntent).where(PaymentIntent.charge_id == c.id))
    db.session.execute(delete(Charge).where(Charge.id == c.id))
    fs.track_delete(PaymentIntent, intent_ids)
    fs.track_delete(Charge, [c.id])
    db.session.expire_all()
    rechain_payments()
    audit.log("super.charge.delete", "charge", charge_id, info)
    db.session.commit()
    return bk


def delete_session(session_id: int, *, user, password, reason):
    """Elimina el movimiento y, en cascada, su cobro y pagos. Libera el parqueadero si estaba ocupado."""
    _authorize(user, password, reason)
    s = db.session.get(AccessSession, session_id)
    if not s:
        raise BusinessError("El movimiento no existe.")
    bk = _safety_backup()
    charge = s.charge
    pay_ids = [p.id for p in charge.payments] if charge else []
    info = {"plate": s.plate, "before": _snap(s, SESSION_FIELDS), "charge": charge.number if charge else None,
            "payments_deleted": len(pay_ids), "reason": reason.strip(), "backup": bk}
    _delete_payments(pay_ids)
    if charge:
        intent_ids = list(db.session.scalars(select(PaymentIntent.id).where(PaymentIntent.charge_id == charge.id)))
        db.session.execute(delete(PaymentIntent).where(PaymentIntent.charge_id == charge.id))
        db.session.execute(delete(Charge).where(Charge.id == charge.id))
        fs.track_delete(PaymentIntent, intent_ids)
        fs.track_delete(Charge, [charge.id])
    db.session.execute(delete(AccessSession).where(AccessSession.id == session_id))
    fs.track_delete(AccessSession, [session_id])
    db.session.expire_all()
    rechain_payments()
    audit.log("super.session.delete", "access_session", session_id, info)
    db.session.commit()
    return bk


def wipe_all(*, user, password, reason, phrase: str, reset_counters: bool):
    """Borra TODOS los movimientos, cobros, pagos e intentos de pago. Conserva residentes, parqueaderos, tarifas,
    usuarios, configuración, licencias y la bitácora."""
    _authorize(user, password, reason)
    if (phrase or "").strip() != WIPE_PHRASE:
        raise BusinessError(f'Escriba exactamente "{WIPE_PHRASE}" para confirmar.')
    bk = _safety_backup()
    counts = {
        "payments": db.session.scalar(select(db.func.count(Payment.id))),
        "charges": db.session.scalar(select(db.func.count(Charge.id))),
        "sessions": db.session.scalar(select(db.func.count(AccessSession.id))),
    }
    db.session.execute(delete(PaymentIntent))
    db.session.execute(delete(Payment))
    db.session.execute(delete(Charge))
    db.session.execute(delete(AccessSession))
    fs.track_truncate(PaymentIntent, Payment, Charge, AccessSession)
    if reset_counters:
        db.session.execute(update(Sequence).values(value=0))
    db.session.expire_all()
    audit.log("super.wipe_all", "system", None, {**counts, "reset_counters": reset_counters,
                                                 "reason": reason.strip(), "backup": bk})
    db.session.commit()
    return counts, bk
