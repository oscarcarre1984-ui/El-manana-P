from datetime import datetime, time, timedelta

import pytest

from app import create_app
from app import constants as C
from app.extensions import db
from app.models import License, ParkingSpace, Resident, Tariff, User, Vehicle
from app.utils import local_today, to_utc
from config import TestConfig

PASSWORD = "Prueba-Segura1"


@pytest.fixture()
def app():
    app = create_app(TestConfig)

    @app.before_request
    def _isolate_login_cache():  # el contexto del fixture es compartido: evita que `g` filtre el usuario entre clientes
        from flask import g
        g.pop("_login_user", None)
        g.pop("license_state", None)

    with app.app_context():
        db.drop_all()
        db.create_all()
        _seed()
        yield app
        db.session.remove()
        db.drop_all()


def _seed():
    db.session.add_all([
        Tariff(name="Visitante auto", kind="visitor", vehicle_type="car", hourly_rate=3000, fraction_minutes=15,
               fraction_rate=900, daily_rate=20000, night_start=time(22, 0), night_end=time(6, 0),
               night_hourly_rate=2000, grace_minutes=10, max_charge=30000),
        Tariff(name="Visitante moto", kind="visitor", vehicle_type="motorcycle", hourly_rate=1500, grace_minutes=10),
        Tariff(name="Residente", kind="resident", hourly_rate=1500, daily_rate=9000, grace_minutes=720),
        Tariff(name="Evento", kind="visitor", hourly_rate=1000, grace_minutes=0, priority=10,
               valid_from=datetime(2030, 1, 1).date(), valid_to=datetime(2030, 1, 2).date()),
        Tariff(name="Mensualidad privado", kind="monthly", monthly_rate=120000, due_day=10),
    ])
    today = local_today()
    db.session.add(License(name="Licencia de pruebas", starts_on=today - timedelta(days=30),
                           ends_on=today + timedelta(days=365), created_by="tests"))
    db.session.add_all([ParkingSpace(code="P-01", location="S1", space_type="car", category="private"),
                        ParkingSpace(code="P-02", location="S1", space_type="car", category="private"),
                        ParkingSpace(code="V-01", location="Vis", space_type="car", category="visitor"),
                        ParkingSpace(code="V-02", location="Vis", space_type="car", category="visitor"),
                        ParkingSpace(code="VM-01", location="Vis", space_type="motorcycle", category="visitor"),
                        ParkingSpace(code="C-01", location="S1", space_type="car", category="communal"),
                        ParkingSpace(code="M-01", location="Motos", space_type="motorcycle", category="communal"),
                        ParkingSpace(code="X-01", location="S1", space_type="car", category="visitor",
                                     status="out_of_service")])
    db.session.flush()
    r1 = Resident(full_name="Ana Residente", tower="A", unit="101", phone="3001234567", email="ana@ejemplo.com")
    r2 = Resident(full_name="Beto Residente", tower="B", unit="202")
    db.session.add_all([r1, r2])
    db.session.flush()
    p1 = db.session.query(ParkingSpace).filter_by(code="P-01").one()
    db.session.add_all([Vehicle(resident_id=r1.id, plate="ABC123", vehicle_type="car", space_id=p1.id),
                        Vehicle(resident_id=r1.id, plate="MOT12A", vehicle_type="motorcycle"),
                        Vehicle(resident_id=r2.id, plate="XYZ789", vehicle_type="car")])
    for username, role, rid in [("admin", C.ROLE_ADMIN, None), ("gerente", C.ROLE_MANAGER, None),
                                ("guarda", C.ROLE_GUARD, None), ("conta", C.ROLE_ACCOUNTING, None),
                                ("super", C.ROLE_SUPER, None),
                                ("ana", C.ROLE_RESIDENT, r1.id), ("beto", C.ROLE_RESIDENT, r2.id)]:
        u = User(username=username, full_name=username.title(), role=role, resident_id=rid)
        u.set_password(PASSWORD)
        db.session.add(u)
    db.session.commit()


@pytest.fixture()
def client(app):
    return app.test_client()


def login(client, username, password=PASSWORD):
    return client.post("/login", data={"username": username, "password": password}, follow_redirects=False)


@pytest.fixture()
def as_user(app):
    def _make(username):
        c = app.test_client()
        r = login(c, username)
        assert r.status_code == 302, "login falló"
        return c
    return _make


def local(y, m, d, hh=0, mm=0):
    """Hora local de Bogotá → UTC naive (como se guarda en BD)."""
    return to_utc(datetime(y, m, d, hh, mm))
