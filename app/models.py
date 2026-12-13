"""Modelo de datos relacional (SQLAlchemy). Fechas en UTC; valores monetarios en pesos enteros (COP)."""
import hashlib
import hmac
import json
from datetime import date, datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
from flask_login import UserMixin
from sqlalchemy import Index, event, func, select, text
from sqlalchemy.types import String, TypeDecorator
from werkzeug.security import check_password_hash, generate_password_hash

from . import constants as C
from .extensions import db, login_manager
from .utils import local_today, utcnow


# --------------------------------------------------------------------------- cifrado de datos personales
class EncryptedString(TypeDecorator):
    """Cifra en reposo (Fernet/AES-128-CBC + HMAC-SHA256) los datos personales sensibles."""

    impl = String
    cache_ok = True

    def _fernet(self) -> Fernet:
        return Fernet(current_app.config["FIELD_ENCRYPTION_KEY"])

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return value
        return self._fernet().encrypt(value.encode()).decode()

    def process_result_value(self, value, dialect):
        if not value:
            return value
        try:
            return self._fernet().decrypt(value.encode()).decode()
        except InvalidToken:
            return "[dato no legible]"


# --------------------------------------------------------------------------- usuarios
class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120))
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    resident_id = db.Column(db.Integer, db.ForeignKey("residents.id"))
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)
    last_login_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    resident = db.relationship("Resident", back_populates="users")

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self):  # Flask-Login
        return self.active

    @property
    def role_label(self):
        return C.ROLES.get(self.role, self.role)

    def can(self, permission: str) -> bool:
        if not self.active:
            return False
        if self.role == C.ROLE_SUPER:  # el súper usuario administra todo, salvo el portal de residentes
            return permission != "portal.use"
        return self.role in C.PERMISSIONS.get(permission, set())

    @property
    def is_locked(self) -> bool:
        return bool(self.locked_until and self.locked_until > utcnow())


@login_manager.user_loader
def load_user(user_id):
    user = db.session.get(User, int(user_id))
    return user if user and user.active else None


# --------------------------------------------------------------------------- residentes y vehículos
class Resident(db.Model):
    __tablename__ = "residents"
    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False, index=True)
    unit = db.Column(db.String(20), nullable=False)  # apartamento o casa
    tower = db.Column(db.String(20), nullable=False, default="")  # torre o bloque
    phone = db.Column(EncryptedString(255))
    email = db.Column(EncryptedString(400))
    status = db.Column(db.String(10), nullable=False, default="active")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    vehicles = db.relationship("Vehicle", back_populates="resident", order_by="Vehicle.plate")
    users = db.relationship("User", back_populates="resident")

    __table_args__ = (db.UniqueConstraint("tower", "unit", "full_name", name="uq_resident_unit_name"),)

    @property
    def location(self):
        return f"{'Torre ' + self.tower + ' – ' if self.tower else ''}Apto/Casa {self.unit}"

    @property
    def is_active(self):
        return self.status == "active"


class Vehicle(db.Model):
    __tablename__ = "vehicles"
    id = db.Column(db.Integer, primary_key=True)
    resident_id = db.Column(db.Integer, db.ForeignKey("residents.id"), nullable=False, index=True)
    plate = db.Column(db.String(10), unique=True, nullable=False, index=True)
    vehicle_type = db.Column(db.String(12), nullable=False, default="car")
    brand = db.Column(db.String(40))
    color = db.Column(db.String(30))
    status = db.Column(db.String(10), nullable=False, default="active")
    space_id = db.Column(db.Integer, db.ForeignKey("parking_spaces.id"))  # parqueadero asignado
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    resident = db.relationship("Resident", back_populates="vehicles")
    space = db.relationship("ParkingSpace", back_populates="assigned_vehicles")

    @property
    def type_label(self):
        return C.VEHICLE_TYPES.get(self.vehicle_type, self.vehicle_type)

    @property
    def is_active(self):
        return self.status == "active"


# --------------------------------------------------------------------------- parqueaderos
class ParkingSpace(db.Model):
    __tablename__ = "parking_spaces"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    location = db.Column(db.String(80), nullable=False)
    space_type = db.Column(db.String(12), nullable=False, default="car")
    category = db.Column(db.String(10), nullable=False, default="communal")
    # Estado administrativo. "Ocupado" se deriva de la sesión abierta (ver `effective_status`).
    status = db.Column(db.String(15), nullable=False, default="available")
    notes = db.Column(db.String(200))

    assigned_vehicles = db.relationship("Vehicle", back_populates="space")
    sessions = db.relationship("AccessSession", back_populates="space")

    __table_args__ = (
        db.CheckConstraint("status IN ('available','reserved','out_of_service')", name="ck_space_status"),
        db.CheckConstraint("category IN ('private','communal','visitor')", name="ck_space_category"),
    )

    @property
    def open_session(self):
        return db.session.scalar(
            select(AccessSession).where(AccessSession.space_id == self.id, AccessSession.exit_at.is_(None)))

    @property
    def effective_status(self):
        return "occupied" if self.open_session else self.status

    @property
    def type_label(self):
        return C.SPACE_TYPES.get(self.space_type, self.space_type)

    @property
    def category_label(self):
        return C.SPACE_CATEGORIES.get(self.category, self.category)


# --------------------------------------------------------------------------- tarifas
class Tariff(db.Model):
    __tablename__ = "tariffs"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="visitor")  # resident | visitor | all | monthly
    vehicle_type = db.Column(db.String(12))  # NULL = todos
    hourly_rate = db.Column(db.Integer, nullable=False, default=0)
    fraction_minutes = db.Column(db.Integer)  # tamaño de la fracción (p. ej. 15)
    fraction_rate = db.Column(db.Integer)  # valor por fracción
    daily_rate = db.Column(db.Integer)  # valor del día completo; también tope por periodo de 24 h
    night_start = db.Column(db.Time)
    night_end = db.Column(db.Time)
    night_hourly_rate = db.Column(db.Integer)
    grace_minutes = db.Column(db.Integer, nullable=False, default=0)
    max_charge = db.Column(db.Integer)  # tope máximo por sesión
    valid_from = db.Column(db.Date)  # eventos / temporadas
    valid_to = db.Column(db.Date)
    priority = db.Column(db.Integer, nullable=False, default=0)
    monthly_rate = db.Column(db.Integer)  # solo kind == "monthly": valor mensual del parqueadero privado
    due_day = db.Column(db.Integer)  # día del mes de vencimiento de la mensualidad (1-28)
    active = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    history = db.relationship("TariffHistory", back_populates="tariff", order_by="TariffHistory.id.desc()")

    FIELDS = ("name", "kind", "vehicle_type", "hourly_rate", "fraction_minutes", "fraction_rate", "daily_rate",
              "night_start", "night_end", "night_hourly_rate", "grace_minutes", "max_charge", "valid_from",
              "valid_to", "priority", "monthly_rate", "due_day", "active")

    def snapshot(self) -> dict:
        out = {}
        for f in self.FIELDS:
            v = getattr(self, f)
            out[f] = v.isoformat() if hasattr(v, "isoformat") else v
        return out

    @property
    def is_special(self):
        return bool(self.valid_from or self.valid_to)


class TariffHistory(db.Model):
    __tablename__ = "tariff_history"
    id = db.Column(db.Integer, primary_key=True)
    tariff_id = db.Column(db.Integer, db.ForeignKey("tariffs.id"), nullable=False, index=True)
    version = db.Column(db.Integer, nullable=False)
    change_type = db.Column(db.String(10), nullable=False)  # create | update
    changes = db.Column(db.Text, nullable=False)  # JSON {campo: [antes, después]}
    snapshot = db.Column(db.Text, nullable=False)
    changed_by = db.Column(db.String(40), nullable=False)
    changed_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    tariff = db.relationship("Tariff", back_populates="history")

    @property
    def changes_dict(self):
        return json.loads(self.changes)


# --------------------------------------------------------------------------- control de accesos
class AccessSession(db.Model):
    """Una permanencia de un vehículo: de la entrada a la salida."""

    __tablename__ = "access_sessions"
    id = db.Column(db.Integer, primary_key=True)
    plate = db.Column(db.String(10), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)  # resident | visitor
    vehicle_type = db.Column(db.String(12), nullable=False, default="car")
    vehicle_id = db.Column(db.Integer, db.ForeignKey("vehicles.id"), index=True)
    resident_id = db.Column(db.Integer, db.ForeignKey("residents.id"), index=True)  # residente dueño o visitado
    visitor_name = db.Column(db.String(120))
    space_id = db.Column(db.Integer, db.ForeignKey("parking_spaces.id"), index=True)
    entry_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    exit_at = db.Column(db.DateTime, index=True)
    entry_by = db.Column(db.String(40), nullable=False)
    exit_by = db.Column(db.String(40))
    source = db.Column(db.String(10), nullable=False, default="manual")  # manual | lpr | qr
    notes = db.Column(db.String(200))
    minutes = db.Column(db.Integer)

    vehicle = db.relationship("Vehicle")
    resident = db.relationship("Resident")
    space = db.relationship("ParkingSpace", back_populates="sessions")
    charge = db.relationship("Charge", back_populates="session", uselist=False)

    __table_args__ = (
        # Garantía a nivel de BD: una sola sesión abierta por placa y por espacio
        Index("uq_open_session_plate", "plate", unique=True, sqlite_where=text("exit_at IS NULL"),
              postgresql_where=text("exit_at IS NULL")),
        Index("uq_open_session_space", "space_id", unique=True, sqlite_where=text("exit_at IS NULL"),
              postgresql_where=text("exit_at IS NULL")),
    )

    @property
    def is_open(self):
        return self.exit_at is None

    @property
    def elapsed_minutes(self) -> int:
        end = self.exit_at or utcnow()
        return max(0, int((end - self.entry_at).total_seconds() // 60))

    @property
    def kind_label(self):
        return C.KINDS.get(self.kind, self.kind)


# --------------------------------------------------------------------------- finanzas
class Sequence(db.Model):
    __tablename__ = "sequences"
    name = db.Column(db.String(20), primary_key=True)
    value = db.Column(db.Integer, nullable=False, default=0)


def next_sequence(name: str) -> int:
    """Consecutivo atómico (UPDATE ... RETURNING dentro de la transacción)."""
    row = db.session.execute(
        db.update(Sequence).where(Sequence.name == name).values(value=Sequence.value + 1).returning(Sequence.value)
    ).first()
    if row is None:
        db.session.add(Sequence(name=name, value=1))
        db.session.flush()
        return 1
    return row[0]


class Charge(db.Model):
    """Cobro. Inmutable en su monto: la tarifa aplicada queda en `breakdown`."""

    __tablename__ = "charges"
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(20), unique=True, nullable=False)
    session_id = db.Column(db.Integer, db.ForeignKey("access_sessions.id"), unique=True)
    resident_id = db.Column(db.Integer, db.ForeignKey("residents.id"), index=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey("vehicles.id"), index=True)
    plate = db.Column(db.String(10), nullable=False, index=True)
    concept = db.Column(db.String(200), nullable=False)
    amount = db.Column(db.Integer, nullable=False)
    tariff_id = db.Column(db.Integer, db.ForeignKey("tariffs.id"))
    breakdown = db.Column(db.Text)  # JSON con el detalle del cálculo
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    due_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(10), nullable=False, default="pending", index=True)  # pending | paid | void
    void_reason = db.Column(db.String(200))
    kind = db.Column(db.String(10), nullable=False, default="usage", server_default="usage")  # usage | monthly
    period = db.Column(db.String(7))  # "AAAA-MM" para mensualidades
    space_id = db.Column(db.Integer, db.ForeignKey("parking_spaces.id"))

    session = db.relationship("AccessSession", back_populates="charge")
    space = db.relationship("ParkingSpace")
    resident = db.relationship("Resident")
    vehicle = db.relationship("Vehicle")
    tariff = db.relationship("Tariff")
    payments = db.relationship("Payment", back_populates="charge", order_by="Payment.id")

    __table_args__ = (
        db.CheckConstraint("amount >= 0", name="ck_charge_amount"),
        # una sola mensualidad vigente por residente, parqueadero y periodo
        Index("uq_monthly_charge", "resident_id", "space_id", "period", unique=True,
              sqlite_where=text("kind = 'monthly' AND status != 'void'"),
              postgresql_where=text("kind = 'monthly' AND status != 'void'")),
    )

    @property
    def is_monthly(self):
        return self.kind == "monthly"

    @property
    def paid_amount(self) -> int:
        return sum(p.amount for p in self.payments if p.status == "valid")

    @property
    def balance(self) -> int:
        return 0 if self.status == "void" else max(0, self.amount - self.paid_amount)

    @property
    def display_status(self) -> str:
        """pending | paid | overdue | void"""
        if self.status == "pending" and self.due_date < local_today():
            return "overdue"
        return self.status

    @property
    def status_label(self):
        return C.CHARGE_STATUS[self.display_status]

    @property
    def breakdown_dict(self):
        return json.loads(self.breakdown) if self.breakdown else {}


class Payment(db.Model):
    __tablename__ = "payments"
    id = db.Column(db.Integer, primary_key=True)
    receipt_number = db.Column(db.String(20), unique=True, nullable=False)
    charge_id = db.Column(db.Integer, db.ForeignKey("charges.id"), nullable=False, index=True)
    amount = db.Column(db.Integer, nullable=False)
    method = db.Column(db.String(12), nullable=False)
    reference = db.Column(db.String(80))
    paid_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    received_by = db.Column(db.String(40), nullable=False)
    channel = db.Column(db.String(10), nullable=False, default="manual")  # manual | gateway
    status = db.Column(db.String(10), nullable=False, default="valid")  # valid | void
    void_reason = db.Column(db.String(200))
    voided_by = db.Column(db.String(40))
    voided_at = db.Column(db.DateTime)
    # Conciliación
    reconciled = db.Column(db.Boolean, nullable=False, default=False)
    reconciled_at = db.Column(db.DateTime)
    reconciled_by = db.Column(db.String(40))
    reconciliation_ref = db.Column(db.String(80))
    # Integridad: HMAC encadenado con el pago anterior
    prev_hash = db.Column(db.String(64), nullable=False, default="")
    record_hash = db.Column(db.String(64), nullable=False, default="")

    charge = db.relationship("Charge", back_populates="payments")

    __table_args__ = (db.CheckConstraint("amount > 0", name="ck_payment_amount"),)

    def compute_hash(self) -> str:
        payload = "|".join(str(x) for x in (
            self.receipt_number, self.charge_id, self.amount, self.method, self.reference or "",
            self.paid_at.isoformat(), self.received_by, self.prev_hash))
        key = current_app.config["SECRET_KEY"]
        key = key.encode() if isinstance(key, str) else key
        return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()

    @property
    def method_label(self):
        return C.PAYMENT_METHODS.get(self.method, self.method)


class PaymentIntent(db.Model):
    """Intento de pago en línea (pasarela). Estructura lista para integrar el proveedor."""

    __tablename__ = "payment_intents"
    id = db.Column(db.Integer, primary_key=True)
    charge_id = db.Column(db.Integer, db.ForeignKey("charges.id"), nullable=False, index=True)
    provider = db.Column(db.String(30), nullable=False)
    external_ref = db.Column(db.String(80), unique=True)
    amount = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(12), nullable=False, default="created")  # created | approved | declined | expired
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    charge = db.relationship("Charge")


# --------------------------------------------------------------------------- licencias y apariencia
class License(db.Model):
    """Periodo de uso autorizado de la aplicación. Lo administra únicamente el súper usuario."""

    __tablename__ = "licenses"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(10), nullable=False, default="active")  # active | suspended
    notes = db.Column(db.String(300))
    created_by = db.Column(db.String(40), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (db.CheckConstraint("ends_on >= starts_on", name="ck_license_dates"),)


class Setting(db.Model):
    """Configuración clave/valor (nombres, colores, textos del recibo, gracia de licencia)."""

    __tablename__ = "settings"
    key = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.Text, nullable=False, default="")


# --------------------------------------------------------------------------- auditoría (solo inserción)
class AuditLog(db.Model):
    __tablename__ = "audit_log"
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    user_id = db.Column(db.Integer)
    username = db.Column(db.String(40), nullable=False, index=True)
    action = db.Column(db.String(40), nullable=False, index=True)
    entity = db.Column(db.String(30))
    entity_id = db.Column(db.String(30))
    details = db.Column(db.Text)
    ip = db.Column(db.String(45))


@event.listens_for(AuditLog, "before_update")
@event.listens_for(AuditLog, "before_delete")
def _audit_immutable(mapper, connection, target):
    raise RuntimeError("La bitácora de auditoría es de solo inserción.")


@event.listens_for(Payment, "before_delete")
def _payment_no_delete(mapper, connection, target):
    raise RuntimeError("Los pagos no se eliminan; deben anularse.")


@event.listens_for(Charge, "before_delete")
def _charge_no_delete(mapper, connection, target):
    raise RuntimeError("Los cobros no se eliminan; deben anularse.")


def due_date_for(created: datetime, days: int = 5) -> date:
    from .utils import to_local
    return to_local(created).date() + timedelta(days=days)
