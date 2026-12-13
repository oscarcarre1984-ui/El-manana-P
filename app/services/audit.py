"""Bitácora de auditoría. Se escribe dentro de la misma transacción del cambio auditado."""
import json

from flask import has_request_context, request
from flask_login import current_user

from ..extensions import db
from ..models import AuditLog


def _jsonable(obj):
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return str(obj)


def log(action: str, entity: str | None = None, entity_id=None, details: dict | None = None,
        username: str | None = None, user_id: int | None = None):
    """Agrega un registro de auditoría a la sesión actual (el llamador hace commit)."""
    if username is None:
        if current_user and current_user.is_authenticated:
            username, user_id = current_user.username, current_user.id
        else:
            username = "sistema"
    ip = None
    if has_request_context():
        ip = (request.remote_addr or "")[:45]
    entry = AuditLog(
        user_id=user_id, username=username, action=action, entity=entity,
        entity_id=str(entity_id) if entity_id is not None else None,
        details=json.dumps(details, ensure_ascii=False, default=_jsonable) if details else None, ip=ip)
    db.session.add(entry)
    return entry


def diff(before: dict, after: dict) -> dict:
    return {k: [before.get(k), after.get(k)] for k in after if before.get(k) != after.get(k)}
