"""Flujo completo: ingreso → salida → liquidación → pago → comprobante → conciliación → reportes."""
from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.extensions import db
from app.models import AccessSession, AuditLog, Charge, Payment, Tariff, TariffHistory, Vehicle
from app.services import access, payments
from app.utils import BusinessError, utcnow
from tests.conftest import PASSWORD, local, login


# ------------------------------------------------------------------ ingreso / salida
def test_visitor_entry_assigns_visitor_space_and_blocks_duplicate(app):
    s = access.register_entry("vis 111", user="guarda", kind="visitor", vehicle_type="car")
    assert s.plate == "VIS111" and s.kind == "visitor" and s.space.category == "visitor"
    with pytest.raises(BusinessError, match="ya tiene un ingreso abierto"):
        access.register_entry("VIS111", user="guarda", kind="visitor", vehicle_type="car")


def test_db_level_unique_open_session(app):
    """Aun saltándose la capa de servicio, la BD impide dos sesiones abiertas de la misma placa."""
    from sqlalchemy.exc import IntegrityError
    access.register_entry("DUP111", user="guarda", kind="visitor", vehicle_type="car")
    db.session.add(AccessSession(plate="DUP111", kind="visitor", vehicle_type="car", entry_by="x"))
    with pytest.raises(IntegrityError):
        db.session.flush()
    db.session.rollback()


def test_resident_entry_uses_assigned_space(app):
    s = access.register_entry("ABC123", user="guarda")
    assert s.kind == "resident" and s.space.code == "P-01"


def test_resident_cannot_enter_as_visitor_and_unknown_cannot_be_resident(app):
    with pytest.raises(BusinessError):
        access.register_entry("ABC123", user="guarda", kind="visitor", vehicle_type="car")
    with pytest.raises(BusinessError):
        access.register_entry("NOPE999", user="guarda", kind="resident")


def test_inactive_vehicle_rejected(app):
    v = db.session.scalar(select(Vehicle).where(Vehicle.plate == "XYZ789"))
    v.status = "inactive"
    db.session.commit()
    with pytest.raises(BusinessError, match="inactivos"):
        access.register_entry("XYZ789", user="guarda")


def test_no_visitor_space_left(app):
    access.register_entry("AAA111", user="guarda", kind="visitor", vehicle_type="car")
    access.register_entry("AAA222", user="guarda", kind="visitor", vehicle_type="car")
    with pytest.raises(BusinessError, match="No hay parqueaderos disponibles"):
        access.register_entry("AAA333", user="guarda", kind="visitor", vehicle_type="car")


def test_out_of_service_and_wrong_type_space_rejected(app):
    from app.models import ParkingSpace
    oos = db.session.scalar(select(ParkingSpace).where(ParkingSpace.code == "X-01"))
    with pytest.raises(BusinessError, match="fuera de servicio"):
        access.register_entry("BBB111", user="guarda", kind="visitor", vehicle_type="car", space_id=oos.id)
    moto = db.session.scalar(select(ParkingSpace).where(ParkingSpace.code == "VM-01"))
    with pytest.raises(BusinessError, match="no es apto"):
        access.register_entry("BBB222", user="guarda", kind="visitor", vehicle_type="car", space_id=moto.id)


def test_space_becomes_available_after_exit_and_minutes_computed(app):
    t0 = local(2026, 3, 2, 10, 0)
    s = access.register_entry("CCC111", user="guarda", kind="visitor", vehicle_type="car", now=t0)
    assert s.space.effective_status == "occupied"
    s, charge, liq = access.register_exit(s, user="guarda", now=t0 + timedelta(minutes=95))
    assert s.minutes == 95 and s.space.effective_status == "available"
    assert charge.amount == 3000 + 3 * 900  # 1 h + 35 min -> 3 fracciones de 15 min (2700 < 3000)
    assert s.exit_at is not None


def test_exit_inside_grace_has_no_charge(app):
    t0 = local(2026, 3, 2, 10, 0)
    s = access.register_entry("DDD111", user="guarda", kind="visitor", vehicle_type="car", now=t0)
    s, charge, liq = access.register_exit(s, user="guarda", now=t0 + timedelta(minutes=5))
    assert charge is None and liq.amount == 0


def test_cannot_exit_twice(app):
    s = access.register_entry("EEE111", user="guarda", kind="visitor", vehicle_type="car")
    access.register_exit(s, user="guarda")
    with pytest.raises(BusinessError):
        access.register_exit(s, user="guarda")


# ------------------------------------------------------------------ pagos
def _charge(app, minutes=130, plate="PAY111"):
    t0 = local(2026, 3, 2, 10, 0)
    s = access.register_entry(plate, user="guarda", kind="visitor", vehicle_type="car", now=t0)
    _, charge, _ = access.register_exit(s, user="guarda", now=t0 + timedelta(minutes=minutes))
    return charge


def test_payment_full_and_receipt(app):
    c = _charge(app)
    assert c.status == "pending" and c.amount > 0
    p = payments.register_payment(c.id, amount=None, method="cash", user="conta")
    assert p.amount == c.amount and p.receipt_number.startswith("REC-")
    db.session.refresh(c)
    assert c.status == "paid" and c.balance == 0
    with pytest.raises(BusinessError, match="ya está pagado"):
        payments.register_payment(c.id, amount=None, method="cash", user="conta")


def test_partial_payments_and_overpayment_rejected(app):
    c = _charge(app)
    first = c.amount // 2
    payments.register_payment(c.id, amount=first, method="cash", user="conta")
    db.session.refresh(c)
    assert c.status == "pending" and c.balance == c.amount - first
    with pytest.raises(BusinessError, match="excede"):
        payments.register_payment(c.id, amount=c.balance + 1, method="cash", user="conta")
    payments.register_payment(c.id, amount=c.balance, method="transfer", user="conta", reference="TRX1")
    db.session.refresh(c)
    assert c.status == "paid"


def test_transfer_requires_reference(app):
    c = _charge(app)
    with pytest.raises(BusinessError, match="referencia"):
        payments.register_payment(c.id, amount=None, method="transfer", user="conta")


def test_void_payment_reopens_charge_and_blocks_reconciled(app):
    c = _charge(app)
    p = payments.register_payment(c.id, amount=None, method="cash", user="conta")

    class U: username = "conta"
    payments.reconcile([p.id], user=U(), reference="CIERRE-1")
    with pytest.raises(BusinessError, match="conciliado"):
        payments.void_payment(p.id, user=U(), reason="error de digitación")
    payments.reconcile([p.id], user=U(), undo=True)
    payments.void_payment(p.id, user=U(), reason="error de digitación")
    db.session.refresh(c)
    assert c.status == "pending" and c.balance == c.amount


def test_integrity_chain_detects_tampering(app):
    c1, c2 = _charge(app), _charge(app, plate="PAY222")
    payments.register_payment(c1.id, amount=None, method="cash", user="conta")
    p2 = payments.register_payment(c2.id, amount=None, method="cash", user="conta")
    assert payments.verify_integrity() == []
    db.session.execute(db.text("UPDATE payments SET amount = amount - 100 WHERE id = :i"), {"i": p2.id})
    db.session.commit()
    assert any("alterado" in x for x in payments.verify_integrity())


def test_payments_and_audit_are_immutable_by_orm(app):
    c = _charge(app)
    p = payments.register_payment(c.id, amount=None, method="cash", user="conta")
    db.session.delete(p)
    with pytest.raises(RuntimeError):
        db.session.flush()
    db.session.rollback()
    log = db.session.scalars(select(AuditLog)).first()
    log.action = "hack"
    with pytest.raises(RuntimeError):
        db.session.flush()
    db.session.rollback()


def test_overdue_status(app):
    c = _charge(app)
    c.due_date = c.due_date - timedelta(days=60)
    db.session.commit()
    assert c.display_status == "overdue"


# ------------------------------------------------------------------ roles y permisos (HTTP)
def test_login_wrong_password_and_lockout(app, client):
    for _ in range(5):
        assert login(client, "guarda", "mala").status_code == 200
    r = login(client, "guarda", PASSWORD)  # ya bloqueado
    assert r.status_code == 200 and "bloqueada" in r.get_data(as_text=True)


def test_anonymous_redirected_to_login(client):
    r = client.get("/dashboard")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_open_redirect_blocked(client):
    r = client.post("/login?next=https://evil.example/", data={"username": "admin", "password": PASSWORD})
    assert "evil.example" not in r.headers["Location"]


@pytest.mark.parametrize("user,path,expected", [
    ("guarda", "/dashboard", 403), ("guarda", "/tarifas/", 403), ("guarda", "/pagos/", 403),
    ("guarda", "/reportes/", 403), ("guarda", "/accesos/", 200), ("guarda", "/parqueaderos/", 200),
    ("conta", "/accesos/", 403), ("conta", "/dashboard", 200), ("conta", "/pagos/", 200), ("conta", "/reportes/", 200),
    ("conta", "/tarifas/nueva", 403), ("conta", "/admin/usuarios", 403), ("conta", "/pagos/conciliacion", 200),
    ("gerente", "/tarifas/nueva", 200), ("gerente", "/admin/usuarios", 403), ("gerente", "/admin/auditoria", 200),
    ("gerente", "/pagos/conciliacion", 403), ("admin", "/admin/usuarios", 200), ("admin", "/admin/respaldos", 200),
    ("ana", "/dashboard", 403), ("ana", "/accesos/", 403), ("ana", "/residentes/", 403), ("ana", "/portal/", 200),
    ("ana", "/portal/disponibilidad", 200), ("ana", "/portal/cobros", 200), ("admin", "/portal/", 403),
])
def test_role_matrix(as_user, user, path, expected):
    assert as_user(user).get(path).status_code == expected


def test_every_page_renders_for_admin(as_user):
    c = as_user("admin")
    for path in ["/dashboard", "/dashboard/data", "/accesos/", "/accesos/historial", "/parqueaderos/",
                 "/parqueaderos/inventario", "/parqueaderos/nuevo", "/residentes/", "/residentes/nuevo",
                 "/residentes/1", "/tarifas/", "/tarifas/nueva", "/tarifas/1/editar", "/tarifas/1/historial",
                 "/tarifas/simulador", "/pagos/", "/pagos/historial", "/pagos/conciliacion", "/reportes/",
                 "/admin/usuarios", "/admin/usuarios/nuevo", "/admin/auditoria", "/admin/respaldos",
                 "/parqueaderos/1/asignar", "/parqueaderos/1/editar", "/residentes/vehiculos/1/editar"]:
        r = c.get(path)
        assert r.status_code == 200, path


def test_guard_console_flow_over_http(as_user):
    c = as_user("guarda")
    info = c.get("/accesos/consulta-placa?plate=abc-123").get_json()
    assert info["registered"] and info["resident"] == "Ana Residente"
    r = c.post("/accesos/entrada", data={"plate": "ABC123"}, follow_redirects=True)
    assert "Ingreso registrado" in r.get_data(as_text=True)
    r = c.post("/accesos/entrada", data={"plate": "ABC123"}, follow_redirects=True)
    assert "ya tiene un ingreso abierto" in r.get_data(as_text=True)
    sess = db.session.scalar(select(AccessSession).where(AccessSession.plate == "ABC123"))
    assert c.get("/accesos/consulta-placa?plate=ABC123").get_json()["open_session_id"] == sess.id
    r = c.post(f"/accesos/{sess.id}/salida", follow_redirects=True)
    assert "Salida registrada" in r.get_data(as_text=True)


def test_visitor_http_entry_exit_charge_payment_receipt(as_user):
    guard, acct = as_user("guarda"), as_user("conta")
    # independiente de la hora a la que se ejecute la prueba: sin franja nocturna
    for t in db.session.scalars(select(Tariff)):
        t.night_start = t.night_end = t.night_hourly_rate = None
    db.session.commit()
    guard.post("/accesos/entrada", data={"plate": "HTT111", "kind": "visitor", "vehicle_type": "car"})
    s = db.session.scalar(select(AccessSession).where(AccessSession.plate == "HTT111"))
    s.entry_at = utcnow() - timedelta(hours=2, minutes=5)
    db.session.commit()
    r = guard.post(f"/accesos/{s.id}/salida")
    assert r.status_code == 302 and "/pagos/cobro/" in r.headers["Location"]
    charge = db.session.scalar(select(Charge).where(Charge.plate == "HTT111"))
    assert charge.amount == 3000 * 2 + 900
    r = guard.post(f"/pagos/cobro/{charge.id}", data={"method": "cash"})  # vigilante puede cobrar efectivo
    assert r.status_code == 302 and "/pagos/comprobante/" in r.headers["Location"]
    p = db.session.scalar(select(Payment).where(Payment.charge_id == charge.id))
    pdf = acct.get(f"/pagos/comprobante/{p.id}.pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    # conciliación por contabilidad
    rr = acct.post("/pagos/conciliacion", data={"payment_id": [p.id], "reference": "CAJA-1", "action": "do"})
    assert rr.status_code == 302, rr.status_code
    db.session.refresh(p)
    assert p.reconciled and p.reconciliation_ref == "CAJA-1"
    # el vigilante no puede anular ni conciliar
    assert guard.post(f"/pagos/{p.id}/anular", data={"reason": "xxxxxx"}).status_code == 403


def test_resident_portal_isolation(as_user):
    c = _charge_for("XYZ789", minutes=60 * 30)  # residente Beto: 30 h
    assert c.resident.full_name == "Beto Residente"
    p = payments.register_payment(c.id, amount=None, method="cash", user="conta")
    ana, beto = as_user("ana"), as_user("beto")
    assert ana.get(f"/portal/comprobante/{p.id}.pdf").status_code == 404
    assert beto.get(f"/portal/comprobante/{p.id}.pdf").status_code == 200
    assert "XYZ789" not in ana.get("/portal/cobros").get_data(as_text=True)
    assert "XYZ789" in beto.get("/portal/cobros").get_data(as_text=True)
    assert ana.post(f"/portal/cobros/{c.id}/pagar").status_code == 404
    r = beto.post(f"/portal/cobros/{_charge_for('XYZ789', 60 * 30, again=True).id}/pagar", follow_redirects=True)
    assert "aún no está habilitado" in r.get_data(as_text=True)


def _charge_for(plate, minutes, again=False):
    t0 = local(2026, 3, 2, 8, 0) if not again else local(2026, 4, 2, 8, 0)
    s = access.register_entry(plate, user="guarda", now=t0)
    _, charge, _ = access.register_exit(s, user="guarda", now=t0 + timedelta(minutes=minutes))
    return charge


# ------------------------------------------------------------------ tarifas: historial
def test_tariff_edit_creates_history_and_audit(as_user):
    admin = as_user("admin")
    t = db.session.scalar(select(Tariff).where(Tariff.name == "Visitante moto"))
    form = {"name": "Visitante moto", "kind": "visitor", "vehicle_type": "motorcycle", "hourly_rate": "1800",
            "grace_minutes": "10", "priority": "0", "active": "1"}
    r = admin.post(f"/tarifas/{t.id}/editar", data=form)
    assert r.status_code == 302
    db.session.refresh(t)
    assert t.hourly_rate == 1800
    h = db.session.scalar(select(TariffHistory).where(TariffHistory.tariff_id == t.id))
    assert h.changed_by == "admin" and h.changes_dict["hourly_rate"] == [1500, 1800]
    assert db.session.scalar(select(AuditLog).where(AuditLog.action == "tariff.update"))


def test_tariff_validation_rejects_bad_input(as_user):
    admin = as_user("admin")
    r = admin.post("/tarifas/nueva", data={"name": "", "kind": "visitor", "hourly_rate": "-5", "fraction_minutes": "15"})
    assert r.status_code == 200 and "obligatorio" in r.get_data(as_text=True)


# ------------------------------------------------------------------ reportes
@pytest.mark.parametrize("key", ["access", "vehicles", "occupancy", "collections", "receivables", "payments", "plate",
                                 "activity"])
def test_reports_html_excel_pdf(as_user, key):
    _charge(None, plate="REP" + key[:3].upper())
    payments.register_payment(db.session.scalar(select(Charge)).id, amount=None, method="cash", user="conta")
    admin = as_user("admin")
    qs = "?plate=REP"
    assert admin.get(f"/reportes/{key}{qs}").status_code == 200
    x = admin.get(f"/reportes/{key}/descargar.xlsx{qs}")
    assert x.status_code == 200 and load_workbook(BytesIO(x.data)).active.max_row >= 3
    p = admin.get(f"/reportes/{key}/descargar.pdf{qs}")
    assert p.status_code == 200 and p.data.startswith(b"%PDF")


def test_activity_report_forbidden_for_accounting(as_user):
    assert as_user("conta").get("/reportes/activity").status_code == 403


def test_excel_neutralizes_formula_injection(app):
    from app.services import reports
    rep = reports.Report("x", "t", ["a"], [["=HYPERLINK(\"http://evil\")"]])
    ws = load_workbook(BytesIO(reports.to_excel(rep))).active
    values = [c.value for row in ws.iter_rows() for c in row if c.value]
    assert not any(isinstance(v, str) and v.startswith("=") for v in values)


def test_collection_report_totals(as_user):
    c1, c2 = _charge(None, plate="TOT111"), _charge(None, plate="TOT222", minutes=200)
    payments.register_payment(c1.id, amount=None, method="cash", user="conta")
    payments.register_payment(c2.id, amount=None, method="electronic", user="conta", reference="AP-1")
    from app.services import reports
    rep = reports.build("collections", d_from=None, d_to=None)
    assert dict(rep.summary)["Pagos"] == 2
    assert sum(r[-1] for r in rep.rows) == c1.amount + c2.amount


# ------------------------------------------------------------------ seguridad / datos personales / API
def test_csrf_enforced_when_enabled(app):
    from config import TestConfig
    class Cfg(TestConfig):
        WTF_CSRF_ENABLED = True
    a = create_app_with(Cfg)
    with a.app_context():
        db.create_all()
        from app.models import User
        u = User(username="u1", full_name="U", role="admin_general")
        u.set_password(PASSWORD)
        db.session.add(u)
        db.session.commit()
    assert a.test_client().post("/login", data={"username": "u1", "password": PASSWORD}).status_code == 400


def create_with(cfg):  # pragma: no cover
    from app import create_app
    return create_app(cfg)


create_app_with = create_with


def test_personal_data_encrypted_at_rest(app):
    raw = db.session.execute(db.text("SELECT phone, email FROM residents WHERE full_name='Ana Residente'")).one()
    assert "3001234567" not in raw[0] and "ana@ejemplo.com" not in raw[1]
    from app.models import Resident
    assert db.session.scalar(select(Resident).where(Resident.full_name == "Ana Residente")).phone == "3001234567"


def test_security_headers_and_no_store(client):
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["Cache-Control"] == "no-store"


def test_device_api_disabled_without_key_and_works_with_key(app, client):
    assert client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "in"}).status_code == 503
    import hashlib
    app.config["DEVICE_API_KEY_SHA256"] = hashlib.sha256(b"clave-dispositivo").hexdigest()
    assert client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "in"},
                       headers={"X-API-Key": "mala"}).status_code == 401
    h = {"X-API-Key": "clave-dispositivo"}
    r = client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "in", "source": "lpr"}, headers=h)
    assert r.status_code == 201
    assert client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "in"}, headers=h).status_code == 409
    r = client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "out"}, headers=h)
    assert r.status_code == 200 and r.get_json()["barrier_open"] is True


def test_payment_webhook_signature_and_idempotency(app, client):
    import hashlib, hmac, json
    from app.models import PaymentIntent
    c = _charge(None, plate="WEB111")
    app.config["PAYMENT_WEBHOOK_SECRET"] = "secreto-webhook"
    db.session.add(PaymentIntent(charge_id=c.id, provider="demo", external_ref="demo-1", amount=c.amount))
    db.session.commit()
    body = json.dumps({"reference": "demo-1", "status": "approved", "transaction_id": "T9"}).encode()
    sig = hmac.new(b"secreto-webhook", body, hashlib.sha256).hexdigest()
    assert client.post("/api/v1/payments/webhook", data=body, headers={"X-Signature": "x"},
                       content_type="application/json").status_code == 401
    ok = client.post("/api/v1/payments/webhook", data=body, headers={"X-Signature": sig}, content_type="application/json")
    assert ok.status_code == 200
    again = client.post("/api/v1/payments/webhook", data=body, headers={"X-Signature": sig}, content_type="application/json")
    assert again.get_json()["status"] == "already_processed"
    assert len(db.session.scalars(select(Payment).where(Payment.charge_id == c.id)).all()) == 1


def test_backup_creation(tmp_path, monkeypatch):
    from app import create_app
    from config import TestConfig
    db_file = tmp_path / "t.db"
    class Cfg(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_file}"
        BACKUP_DIR = str(tmp_path / "bk")
        BACKUP_KEEP = 2
    a = create_app(Cfg)
    with a.app_context():
        db.create_all()
        from app.services.backup import create_backup, list_backups
        import time
        for _ in range(3):
            create_backup(); time.sleep(1.05)
        assert len(list_backups()) == 2
        db.session.remove(); db.drop_all()


def test_audit_trail_records_key_actions(as_user):
    guard = as_user("guarda")
    guard.post("/accesos/entrada", data={"plate": "AUD111", "kind": "visitor", "vehicle_type": "car"})
    actions = {a.action for a in db.session.scalars(select(AuditLog))}
    assert {"auth.login", "access.entry"} <= actions
    e = db.session.scalar(select(AuditLog).where(AuditLog.action == "access.entry"))
    assert e.username == "guarda" and e.at is not None


# ------------------------------------------------------------------ PWA (app instalable)
def test_pwa_manifest_service_worker_and_icons(client):
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.mimetype == "application/manifest+json"
    data = m.get_json()
    assert data["display"] == "standalone" and data["start_url"].startswith("/")
    sizes = {i["sizes"] for i in data["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.mimetype == "application/javascript"
    assert sw.headers["Service-Worker-Allowed"] == "/"
    body = sw.get_data(as_text=True)
    assert "/offline" in body and 'req.method !== "GET"' in body
    assert client.get("/offline").status_code == 200


def test_pwa_tags_present_in_pages(client, as_user):
    for html in (client.get("/login").get_data(as_text=True), as_user("admin").get("/dashboard").get_data(as_text=True)):
        assert 'rel="manifest"' in html and "apple-touch-icon" in html and 'name="theme-color"' in html
