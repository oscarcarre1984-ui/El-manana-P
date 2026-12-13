"""Pagos: registro, anulación, conciliación, verificación de integridad y puerto para pasarela de pagos."""
import secrets
from datetime import datetime

from flask import current_app
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import Charge, Payment, PaymentIntent, next_sequence
from ..utils import BusinessError, utcnow
from . import audit


def _lock_charge(charge_id: int) -> Charge:
    charge = db.session.get(Charge, charge_id, with_for_update=True)
    if not charge:
        raise BusinessError("El cobro no existe.")
    return charge


def _last_hash() -> str:
    h = db.session.scalar(select(Payment.record_hash).order_by(Payment.id.desc()).limit(1))
    return h or ""


def register_payment(charge_id: int, *, amount: int | None, method: str, user, reference: str | None = None,
                     channel: str = "manual", now: datetime | None = None, commit: bool = True) -> Payment:
    username = user if isinstance(user, str) else user.username
    if method not in C.PAYMENT_METHODS:
        raise BusinessError("Medio de pago no válido.")
    if method in ("transfer", "electronic") and not (reference or "").strip():
        raise BusinessError("Ingrese la referencia o número de aprobación de la transacción.")

    charge = _lock_charge(charge_id)
    if charge.status == "void":
        raise BusinessError("El cobro está anulado.")
    balance = charge.balance
    if balance <= 0:
        raise BusinessError("El cobro ya está pagado.")
    amount = balance if amount is None else amount
    if amount <= 0:
        raise BusinessError("El valor del pago debe ser mayor que cero.")
    if amount > balance:
        raise BusinessError("El valor excede el saldo pendiente del cobro.")

    payment = Payment(
        receipt_number=f"REC-{next_sequence('receipt'):06d}", charge_id=charge.id, amount=amount, method=method,
        reference=(reference or "").strip() or None, paid_at=now or utcnow(), received_by=username, channel=channel,
        prev_hash=_last_hash())
    payment.record_hash = payment.compute_hash()
    db.session.add(payment)
    db.session.flush()
    db.session.refresh(charge)
    if charge.paid_amount >= charge.amount:
        charge.status = "paid"
    audit.log("payment.create", "payment", payment.id,
              {"receipt": payment.receipt_number, "charge": charge.number, "amount": amount, "method": method,
               "reference": payment.reference, "channel": channel}, username=username)
    if commit:
        db.session.commit()
    return payment


def void_payment(payment_id: int, *, user, reason: str) -> Payment:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Indique el motivo de la anulación (mínimo 5 caracteres).")
    payment = db.session.get(Payment, payment_id)
    if not payment:
        raise BusinessError("El pago no existe.")
    if payment.status == "void":
        raise BusinessError("El pago ya está anulado.")
    if payment.reconciled:
        raise BusinessError("El pago ya fue conciliado; revierta la conciliación antes de anularlo.")
    charge = _lock_charge(payment.charge_id)
    payment.status, payment.void_reason = "void", reason
    payment.voided_by, payment.voided_at = user.username, utcnow()
    if charge.status == "paid":
        charge.status = "pending"
    audit.log("payment.void", "payment", payment.id,
              {"receipt": payment.receipt_number, "amount": payment.amount, "reason": reason})
    db.session.commit()
    return payment


def void_charge(charge_id: int, *, user, reason: str) -> Charge:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Indique el motivo de la anulación (mínimo 5 caracteres).")
    charge = _lock_charge(charge_id)
    if charge.status == "void":
        raise BusinessError("El cobro ya está anulado.")
    if charge.paid_amount > 0:
        raise BusinessError("El cobro tiene pagos aplicados; anule primero los pagos.")
    charge.status, charge.void_reason = "void", reason
    audit.log("charge.void", "charge", charge.id, {"number": charge.number, "amount": charge.amount, "reason": reason})
    db.session.commit()
    return charge


def reconcile(payment_ids: list[int], *, user, reference: str | None = None, undo: bool = False) -> int:
    """Marca pagos como conciliados contra el extracto bancario / cierre de caja."""
    n = 0
    for p in db.session.scalars(select(Payment).where(Payment.id.in_(payment_ids))):
        if p.status != "valid":
            continue
        if undo and p.reconciled:
            p.reconciled, p.reconciled_at, p.reconciled_by, p.reconciliation_ref = False, None, None, None
            n += 1
        elif not undo and not p.reconciled:
            p.reconciled, p.reconciled_at = True, utcnow()
            p.reconciled_by, p.reconciliation_ref = user.username, (reference or "").strip() or None
            n += 1
    if n:
        audit.log("payment.unreconcile" if undo else "payment.reconcile", "payment", None,
                  {"count": n, "ids": payment_ids, "reference": reference})
    db.session.commit()
    return n


def verify_integrity() -> list[str]:
    """Recorre la cadena de pagos y reporta cualquier alteración."""
    problems, prev = [], ""
    for p in db.session.scalars(select(Payment).order_by(Payment.id)):
        if p.prev_hash != prev:
            problems.append(f"{p.receipt_number}: la cadena de integridad está rota.")
        elif p.compute_hash() != p.record_hash:
            problems.append(f"{p.receipt_number}: el registro fue alterado.")
        prev = p.record_hash
    for c in db.session.scalars(select(Charge).where(Charge.status == "paid")):
        if c.paid_amount < c.amount:
            problems.append(f"{c.number}: marcado como pagado pero con pagos insuficientes.")
    return problems


# --------------------------------------------------------------------------- pasarela de pagos (puerto)
class PaymentGateway:
    """Contrato que debe implementar cada proveedor (Wompi, PayU, Mercado Pago, Stripe...).

    1. `create_checkout` devuelve la URL de pago del proveedor para un `PaymentIntent`.
    2. El proveedor llama al webhook `/api/v1/payments/webhook`; se valida la firma con
       PAYMENT_WEBHOOK_SECRET y se registra el pago con `register_payment(channel="gateway")`.
    """

    name = "none"
    enabled = False

    def create_checkout(self, intent: PaymentIntent, return_url: str) -> str:
        raise NotImplementedError


class DisabledGateway(PaymentGateway):
    pass


_gateway: PaymentGateway = DisabledGateway()


def get_gateway() -> PaymentGateway:
    return _gateway


def set_gateway(gateway: PaymentGateway):
    global _gateway
    _gateway = gateway


def create_intent(charge: Charge) -> PaymentIntent:
    gw = get_gateway()
    if not gw.enabled:
        raise BusinessError("El pago en línea aún no está habilitado. Realice el pago en administración.")
    if charge.balance <= 0:
        raise BusinessError("El cobro no tiene saldo pendiente.")
    intent = PaymentIntent(charge_id=charge.id, provider=gw.name, amount=charge.balance,
                           external_ref=f"{gw.name}-{secrets.token_hex(8)}")
    db.session.add(intent)
    db.session.commit()
    return intent
