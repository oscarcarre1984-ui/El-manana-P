"""API de integración (cámaras LPR, lectores QR, barreras y pasarelas de pago).

Autenticación por dispositivo con API key (se compara el SHA-256 contra DEVICE_API_KEY_SHA256) y por firma
HMAC-SHA256 para el webhook de la pasarela. Si no se configuran los secretos, los endpoints responden 503.
"""
import hashlib
import hmac

from flask import Blueprint, current_app, jsonify, request

from ..extensions import db
from ..models import AccessSession, PaymentIntent
from ..services import access as svc
from ..services import payments as pay
from ..utils import BusinessError, normalize_plate

bp = Blueprint("api", __name__, url_prefix="/api/v1")


def _device_ok() -> bool | None:
    expected = current_app.config["DEVICE_API_KEY_SHA256"]
    if not expected:
        return None
    given = hashlib.sha256((request.headers.get("X-API-Key") or "").encode()).hexdigest()
    return hmac.compare_digest(given, expected)


@bp.post("/access/events")
def access_event():
    """Evento de un lector: {"plate": "ABC123", "direction": "in|out", "source": "lpr|qr", "vehicle_type": "car"}.

    Para residentes registrados opera automáticamente. Para placas desconocidas (visitantes) solo se acepta si
    se envía `vehicle_type`; el sistema asigna un espacio de visitantes libre.
    """
    ok = _device_ok()
    if ok is None:
        return jsonify(error="Integración de dispositivos no configurada"), 503
    if not ok:
        return jsonify(error="No autorizado"), 401
    body = request.get_json(silent=True) or {}
    plate = normalize_plate(body.get("plate"))
    direction, source = body.get("direction"), body.get("source", "lpr")
    if direction not in ("in", "out") or source not in ("lpr", "qr") or not plate:
        return jsonify(error="Solicitud inválida"), 400
    try:
        if direction == "in":
            s = svc.register_entry(plate, user="dispositivo", vehicle_type=body.get("vehicle_type"), source=source)
            return jsonify(session_id=s.id, space=s.space.code), 201
        sess = svc.open_session_for(plate)
        if not sess:
            return jsonify(error="No hay ingreso abierto para la placa"), 409
        sess, charge, liq = svc.register_exit(sess, user="dispositivo", source=source)
        return jsonify(session_id=sess.id, minutes=liq.minutes, amount=liq.amount,
                       charge=charge.number if charge else None, barrier_open=liq.amount == 0), 200
    except BusinessError as e:
        db.session.rollback()
        return jsonify(error=str(e)), 409


@bp.post("/payments/webhook")
def payment_webhook():
    """Confirmación de la pasarela. Cabecera X-Signature = HMAC-SHA256(secret, cuerpo crudo) en hex."""
    secret = current_app.config["PAYMENT_WEBHOOK_SECRET"]
    if not secret:
        return jsonify(error="Pasarela no configurada"), 503
    raw = request.get_data()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, request.headers.get("X-Signature", "")):
        return jsonify(error="Firma inválida"), 401
    body = request.get_json(silent=True) or {}
    intent = db.session.scalar(db.select(PaymentIntent).where(PaymentIntent.external_ref == body.get("reference")))
    if not intent:
        return jsonify(error="Intento de pago desconocido"), 404
    if intent.status == "approved":
        return jsonify(status="already_processed"), 200  # idempotente
    if body.get("status") != "approved":
        intent.status = "declined"
        db.session.commit()
        return jsonify(status="declined"), 200
    try:
        pay.register_payment(intent.charge_id, amount=intent.amount, method="electronic", user=intent.provider,
                             reference=str(body.get("transaction_id", intent.external_ref)), channel="gateway")
        intent.status = "approved"
        db.session.commit()
    except BusinessError as e:
        db.session.rollback()
        return jsonify(error=str(e)), 409
    return jsonify(status="ok"), 200
