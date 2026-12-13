"""Utilidades: zona horaria, formato, validación de formularios y paginación."""
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import current_app
from sqlalchemy import func, select

from .extensions import db


class BusinessError(Exception):
    """Error de regla de negocio con mensaje seguro para mostrar al usuario."""


# --------------------------------------------------------------------------- tiempo
def utcnow() -> datetime:
    """Fecha/hora UTC sin tzinfo. Toda la base de datos almacena UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_tz() -> ZoneInfo:
    return ZoneInfo(current_app.config["TIMEZONE"])


def to_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(local_tz()).replace(tzinfo=None)


def to_utc(local_dt: datetime) -> datetime:
    return local_dt.replace(tzinfo=local_tz()).astimezone(timezone.utc).replace(tzinfo=None)


def local_today() -> date:
    return to_local(utcnow()).date()


def day_bounds(d: date) -> tuple[datetime, datetime]:
    """Límites UTC [inicio, fin) de un día calendario local."""
    start = to_utc(datetime.combine(d, time.min))
    return start, to_utc(datetime.combine(d + timedelta(days=1), time.min))


def range_bounds(d_from: date | None, d_to: date | None):
    start = day_bounds(d_from)[0] if d_from else None
    end = day_bounds(d_to)[1] if d_to else None
    return start, end


# --------------------------------------------------------------------------- formato
def fmt_money(value) -> str:
    value = int(value or 0)
    return "$ " + f"{value:,}".replace(",", ".")


def fmt_dt(dt: datetime | None, with_seconds: bool = False) -> str:
    if not dt:
        return "—"
    return to_local(dt).strftime("%d/%m/%Y %H:%M" + (":%S" if with_seconds else ""))


def fmt_date(d) -> str:
    if not d:
        return "—"
    if isinstance(d, datetime):
        d = to_local(d)
    return d.strftime("%d/%m/%Y")


def fmt_minutes(minutes) -> str:
    if minutes is None:
        return "—"
    minutes = int(minutes)
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} d")
    if hours:
        parts.append(f"{hours} h")
    parts.append(f"{mins} min")
    return " ".join(parts)


PLATE_RE = re.compile(r"^[A-Z0-9]{3,10}$")


def normalize_plate(raw: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


# --------------------------------------------------------------------------- formularios
class Form:
    """Validador mínimo del lado servidor. Nunca se confía en la validación del cliente."""

    def __init__(self, data=None):
        self.data = data or {}
        self.errors: dict[str, str] = {}
        self.values: dict[str, object] = {}

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, name: str, msg: str):
        self.errors.setdefault(name, msg)

    def _raw(self, name: str) -> str:
        v = self.data.get(name)
        return v.strip() if isinstance(v, str) else ""

    def text(self, name, label, required=False, max_len=120, min_len=0, pattern=None, upper=False, lower=False, msg=None):
        v = self._raw(name)
        if upper:
            v = v.upper()
        if lower:
            v = v.lower()
        self.values[name] = v
        if not v:
            if required:
                self.error(name, f"{label} es obligatorio.")
            return v or None
        if len(v) > max_len:
            self.error(name, f"{label} no puede superar {max_len} caracteres.")
        elif len(v) < min_len:
            self.error(name, f"{label} debe tener al menos {min_len} caracteres.")
        elif pattern and not re.fullmatch(pattern, v):
            self.error(name, msg or f"{label} tiene un formato inválido.")
        return v

    def email(self, name, label, required=False):
        return self.text(
            name, label, required, 120, pattern=r"[^@\s]+@[^@\s]+\.[^@\s]+", lower=True,
            msg=f"{label} no es un correo válido.",
        )

    def phone(self, name, label, required=False):
        return self.text(name, label, required, 20, pattern=r"\+?[0-9 ()-]{7,20}", msg=f"{label} no es válido.")

    def plate(self, name="plate", label="La placa", required=True):
        raw = normalize_plate(self.data.get(name))
        self.values[name] = raw
        if not raw:
            if required:
                self.error(name, f"{label} es obligatoria.")
            return None
        if not PLATE_RE.match(raw):
            self.error(name, f"{label} debe tener entre 3 y 10 letras o números.")
        return raw

    def choice(self, name, label, choices, required=True, default=None):
        v = self._raw(name) or (default or "")
        self.values[name] = v
        if not v:
            if required:
                self.error(name, f"Seleccione {label.lower()}.")
            return None
        if v not in choices:
            self.error(name, f"{label} no es válido.")
            return None
        return v

    def integer(self, name, label, required=True, min_value=0, max_value=100_000_000, default=None):
        v = self._raw(name)
        self.values[name] = v if v != "" else (default if default is not None else "")
        if v == "":
            if required and default is None:
                self.error(name, f"{label} es obligatorio.")
                return None
            return default
        try:
            n = int(v)
        except ValueError:
            self.error(name, f"{label} debe ser un número entero.")
            return None
        if n < min_value or n > max_value:
            self.error(name, f"{label} debe estar entre {min_value} y {max_value}.")
            return None
        return n

    def ref_id(self, name, label, required=False):
        """Identificador de clave foránea enviado desde un <select>."""
        return self.integer(name, label, required, 1, 2_000_000_000)

    def date(self, name, label, required=False):
        v = self._raw(name)
        self.values[name] = v
        if not v:
            if required:
                self.error(name, f"{label} es obligatoria.")
            return None
        try:
            return date.fromisoformat(v)
        except ValueError:
            self.error(name, f"{label} no es una fecha válida.")
            return None

    def time(self, name, label, required=False):
        v = self._raw(name)
        self.values[name] = v
        if not v:
            if required:
                self.error(name, f"{label} es obligatoria.")
            return None
        try:
            return time.fromisoformat(v).replace(second=0, microsecond=0)
        except ValueError:
            self.error(name, f"{label} no es una hora válida.")
            return None

    def datetime_local(self, name, label, required=False):
        """<input type="datetime-local"> -> datetime naive en hora local."""
        v = self._raw(name)
        self.values[name] = v
        if not v:
            if required:
                self.error(name, f"{label} es obligatoria.")
            return None
        try:
            return datetime.fromisoformat(v).replace(tzinfo=None, microsecond=0)
        except ValueError:
            self.error(name, f"{label} no es una fecha y hora válida.")
            return None

    def flag(self, name) -> bool:
        v = self._raw(name) in {"1", "on", "true", "yes"}
        self.values[name] = v
        return v


def parse_date_arg(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def paginate(stmt, page: int | None = None, per_page: int | None = None):
    per_page = per_page or current_app.config["PER_PAGE"]
    return db.paginate(stmt, page=page or 1, per_page=per_page, error_out=False)


def count(stmt) -> int:
    return db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
