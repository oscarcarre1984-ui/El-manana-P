"""Licenciamiento: la aplicación solo opera mientras exista una licencia activa y vigente."""
from dataclasses import dataclass
from datetime import date

from flask import g, has_app_context
from sqlalchemy import select

from ..extensions import db
from ..models import License
from ..utils import local_today
from . import settings

EXPIRING_DAYS = 15


@dataclass
class LicenseState:
    status: str            # ok | expiring | grace | expired | suspended | none
    license: License | None
    days_left: int | None  # días hasta el vencimiento (ok/expiring) o hasta cerrar la gracia (grace)

    @property
    def blocked(self) -> bool:
        return self.status in ("expired", "suspended", "none")

    @property
    def warning(self) -> bool:
        return self.status in ("expiring", "grace")

    @property
    def message(self) -> str:
        return {
            "ok": "Licencia vigente.",
            "expiring": f"La licencia vence en {self.days_left} día(s).",
            "grace": f"La licencia venció; el acceso se bloqueará en {self.days_left} día(s).",
            "expired": "La licencia de uso de la aplicación está vencida.",
            "suspended": "La licencia de uso de la aplicación está suspendida.",
            "none": "No hay una licencia de uso registrada.",
        }[self.status]


def compute(today: date | None = None) -> LicenseState:
    today = today or local_today()
    lics = db.session.scalars(select(License)).all()
    covering = [l for l in lics if l.starts_on <= today <= l.ends_on]
    active = [l for l in covering if l.status == "active"]
    if active:
        best = max(active, key=lambda l: l.ends_on)
        days = (best.ends_on - today).days
        return LicenseState("expiring" if days <= EXPIRING_DAYS else "ok", best, days)
    if covering:
        return LicenseState("suspended", max(covering, key=lambda l: l.ends_on), None)
    past = [l for l in lics if l.status == "active" and l.ends_on < today]
    if past:
        last = max(past, key=lambda l: l.ends_on)
        grace = int(settings.get("license_grace_days") or 0)
        elapsed = (today - last.ends_on).days
        if elapsed <= grace:
            return LicenseState("grace", last, grace - elapsed)
        return LicenseState("expired", last, None)
    return LicenseState("none", None, None)


def current() -> LicenseState:
    if has_app_context():
        if "license_state" not in g:
            g.license_state = compute()
        return g.license_state
    return compute()


def invalidate():
    g.pop("license_state", None)
