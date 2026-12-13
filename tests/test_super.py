"""Súper usuario: licencias, apariencia, corrección de transacciones, mensualidades y comprobante imprimible."""
import json
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import constants as C
from app.extensions import db
from app.models import (AccessSession, AuditLog, Charge, License, ParkingSpace, Payment, Resident, Setting, User,
                        Vehicle)
from app.services import access, license as lic
from app.services import monthly, payments
from app.services import settings as cfg
from app.utils import BusinessError, local_today, utcnow
from tests.conftest import PASSWORD, local, login

REASON = "Corrección solicitada por la administración"


def _png(size=(64, 64), color=(200, 30, 30), fmt="PNG") -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


def _paid_charge(plate="XYZ789", minutes=60 * 30, again=False):
    t0 = local(2026, 3, 2, 8, 0) if not again else local(2026, 4, 2, 8, 0)
    s = access.register_entry(plate, user="guarda", now=t0)
    _, charge, _ = access.register_exit(s, user="guarda", now=t0 + timedelta(minutes=minutes))
    p = payments.register_payment(charge.id, amount=None, method="cash", user="conta")
    return s, charge, p


# =========================================================================== licencias
def _set_license(starts, ends, status="active"):
    for l in db.session.scalars(select(License)):
        db.session.delete(l)
    db.session.add(License(name="L", starts_on=starts, ends_on=ends, status=status, created_by="t"))
    db.session.commit()


def test_valid_license_allows_use(as_user):
    assert as_user("admin").get("/dashboard").status_code == 200


def test_expired_license_blocks_everyone_but_super(as_user, client):
    today = local_today()
    _set_license(today - timedelta(days=400), today - timedelta(days=30))
    r = as_user("admin").get("/dashboard")
    assert r.status_code == 302 and "/super/licencia-vencida" in r.headers["Location"]
    assert as_user("guarda").get("/accesos/").status_code == 302
    page = client.get("/super/licencia-vencida")
    assert page.status_code == 402 and "licencia" in page.get_data(as_text=True).lower()
    # el login sigue disponible y el súper usuario nunca se bloquea
    assert client.get("/login").status_code == 200
    sup = as_user("super")
    assert sup.get("/super/licencias").status_code == 200
    assert sup.get("/dashboard").status_code == 200


def test_expired_license_json_api_returns_402(client):
    today = local_today()
    _set_license(today - timedelta(days=400), today - timedelta(days=30))
    r = client.post("/api/v1/access/events", json={"plate": "ABC123", "direction": "in"})
    assert r.status_code == 402 and r.get_json()["error"] == "Licencia de uso vencida"
    # el webhook de pagos no se corta por licencia (responde por su propia autenticación)
    assert client.post("/api/v1/payments/webhook", json={}).status_code != 402


def test_license_grace_period(as_user):
    today = local_today()
    _set_license(today - timedelta(days=100), today - timedelta(days=2))  # gracia por defecto = 3 días
    assert lic.compute().status == "grace"
    assert as_user("admin").get("/dashboard").status_code == 200
    _set_license(today - timedelta(days=100), today - timedelta(days=4))
    assert lic.compute().status == "expired"


def test_suspended_and_missing_license_block(as_user):
    today = local_today()
    _set_license(today - timedelta(days=10), today + timedelta(days=100), status="suspended")
    assert lic.compute().status == "suspended"
    assert as_user("admin").get("/dashboard").status_code == 302
    for l in db.session.scalars(select(License)):
        db.session.delete(l)
    db.session.commit()
    assert lic.compute().status == "none"


def test_expiring_license_shows_warning_banner(as_user):
    today = local_today()
    _set_license(today - timedelta(days=300), today + timedelta(days=5))
    assert lic.compute().status == "expiring"
    html = as_user("admin").get("/dashboard").get_data(as_text=True)
    assert "La licencia vence en 5 día(s)" in html


def test_super_manages_licenses_with_audit(as_user):
    sup = as_user("super")
    today = local_today()
    r = sup.post("/super/licencias/nueva", data={
        "name": "Licencia 2027", "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=30)).isoformat(),
        "status": "active"})
    assert r.status_code == 302
    row = db.session.scalar(select(License).where(License.name == "Licencia 2027"))
    assert row and db.session.scalar(select(AuditLog).where(AuditLog.action == "license.create"))
    old_end = row.ends_on
    assert sup.post(f"/super/licencias/{row.id}/extender", data={"months": "12"}).status_code == 302
    db.session.refresh(row)
    assert row.ends_on.year == old_end.year + 1 or (row.ends_on - old_end).days >= 360
    bad = sup.post("/super/licencias/nueva", data={
        "name": "x", "starts_on": today.isoformat(), "ends_on": (today - timedelta(days=1)).isoformat()})
    assert bad.status_code == 200 and "anterior" in bad.get_data(as_text=True)
    assert sup.post(f"/super/licencias/{row.id}/extender", data={"months": "7"}).status_code == 302
    assert sup.post(f"/super/licencias/{row.id}/eliminar").status_code == 302
    assert db.session.get(License, row.id) is None


# =========================================================================== permisos
@pytest.mark.parametrize("user", ["admin", "gerente", "guarda", "conta", "ana"])
@pytest.mark.parametrize("path", ["/super/", "/super/licencias", "/super/apariencia", "/super/transacciones",
                                  "/super/transacciones/borrar-todo"])
def test_only_super_reaches_super_module(as_user, user, path):
    assert as_user(user).get(path).status_code == 403


def test_anonymous_cannot_reach_super(client):
    r = client.get("/super/licencias")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_super_pages_render(as_user):
    c = as_user("super")
    s, charge, p = _paid_charge()
    for path in ["/super/", "/super/licencias", "/super/licencias/nueva", "/super/licencias/1/editar",
                 "/super/apariencia", "/super/transacciones", "/super/transacciones?tab=charges",
                 "/super/transacciones?tab=sessions", f"/super/pagos/{p.id}/editar",
                 f"/super/cobros/{charge.id}/editar", f"/super/movimientos/{s.id}/editar",
                 f"/super/eliminar/payments/{p.id}", f"/super/eliminar/charges/{charge.id}",
                 f"/super/eliminar/sessions/{s.id}", "/super/transacciones/borrar-todo", "/mensualidades/",
                 "/pagos/", "/dashboard"]:
        assert c.get(path).status_code == 200, path
    assert c.get("/super/eliminar/otra/1").status_code == 404


def test_super_home_redirect_and_no_portal(as_user):
    c = as_user("super")
    assert c.get("/portal/").status_code == 403


def test_admin_cannot_see_or_create_super_users(as_user):
    admin = as_user("admin")
    html = admin.get("/admin/usuarios").get_data(as_text=True)
    assert "superusuario" not in html and "Súper Usuario" not in html
    sup = db.session.scalar(select(User).where(User.username == "super"))
    assert admin.get(f"/admin/usuarios/{sup.id}/editar").status_code in (403, 404)
    r = admin.post("/admin/usuarios/nuevo", data={
        "username": "falso", "full_name": "Falso Super", "role": C.ROLE_SUPER, "password": "Clave-Muy-Larga9!",
        "password2": "Clave-Muy-Larga9!"})
    assert db.session.scalar(select(User).where(User.username == "falso")) is None
    assert r.status_code == 200  # el formulario se rechaza con errores


# =========================================================================== apariencia
def test_appearance_save_text_and_color(as_user):
    c = as_user("super")
    data = {"app_name": "ParkMax", "org_name": "Conjunto Los Pinos", "org_nit": "900.123.456-7",
            "org_address": "Calle 1 # 2-3", "org_city": "Bogotá", "org_phone": "6011234567",
            "brand_color": "#0b3d91", "receipt_footer": "Gracias, vuelva pronto", "receipt_format": "carta",
            "receipt_autoprint": "1", "license_grace_days": "5"}
    r = c.post("/super/apariencia", data=data, content_type="multipart/form-data")
    assert r.status_code == 302
    assert cfg.get("org_name") == "Conjunto Los Pinos" and cfg.get("receipt_format") == "carta"
    assert cfg.get("receipt_autoprint") == "1" and cfg.get("license_grace_days") == "5"
    html = c.get("/dashboard").get_data(as_text=True)
    assert "Conjunto Los Pinos" in html and "ParkMax" in html
    css = c.get("/branding/theme.css")
    assert css.status_code == 200 and "#0b3d91" in css.get_data(as_text=True) and css.mimetype == "text/css"
    assert db.session.scalar(select(AuditLog).where(AuditLog.action == "settings.update"))


def test_appearance_rejects_bad_input(as_user):
    c = as_user("super")
    base = {"app_name": "A", "org_name": "B", "receipt_format": "ticket", "license_grace_days": "3"}
    for bad in ("#ffff00", "rojo", "#12345", "javascript:alert(1)", "#fff;}body{display:none"):
        r = c.post("/super/apariencia", data={**base, "brand_color": bad}, content_type="multipart/form-data")
        assert r.status_code == 200, bad
        assert cfg.get("brand_color") == cfg.DEFAULTS["brand_color"], bad
    r = c.post("/super/apariencia", data={**base, "app_name": "", "brand_color": "#0b3d91"},
               content_type="multipart/form-data")
    assert r.status_code == 200
    r = c.post("/super/apariencia", data={**base, "brand_color": "#0b3d91", "license_grace_days": "999"},
               content_type="multipart/form-data")
    assert r.status_code == 200


def test_theme_css_never_contains_injected_values(app):
    db.session.add(Setting(key="brand_color", value="#fff;}body{display:none"))
    db.session.commit()
    css = cfg.theme_css()
    assert "display:none" not in css and cfg.DEFAULTS["brand_color"] in css


def test_logo_upload_valid_and_served(as_user):
    c = as_user("super")
    base = {"app_name": "A", "org_name": "B", "brand_color": "#0b3d91", "receipt_format": "ticket",
            "license_grace_days": "3"}
    r = c.post("/super/apariencia", data={**base, "logo": (BytesIO(_png((800, 600))), "logo.png")},
               content_type="multipart/form-data")
    assert r.status_code == 302
    img = c.get("/branding/logo.png")
    assert img.status_code == 200 and img.mimetype == "image/png"
    with Image.open(BytesIO(img.data)) as im:
        assert max(im.size) <= 400  # se reduce y se re-codifica
    assert 'class="logo-img"' in c.get("/dashboard").get_data(as_text=True)
    # logo en el comprobante imprimible y en el PDF
    _, _, p = _paid_charge()
    html = as_user("conta").get(f"/pagos/comprobante/{p.id}/imprimir").get_data(as_text=True)
    assert "rc-logo" in html
    assert as_user("conta").get(f"/pagos/comprobante/{p.id}.pdf").data.startswith(b"%PDF")
    # quitar logo
    c.post("/super/apariencia", data={**base, "remove_logo": "1"}, content_type="multipart/form-data")
    assert c.get("/branding/logo.png").status_code == 404


@pytest.mark.parametrize("name,payload", [
    ("x.png", b"esto no es una imagen"), ("x.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>"),
    ("x.png", b""), ("x.gif", _png(fmt="GIF")), ("x.png", b"<html><script>alert(1)</script></html>")])
def test_logo_upload_rejects_invalid(as_user, name, payload):
    c = as_user("super")
    base = {"app_name": "A", "org_name": "B", "brand_color": "#0b3d91", "receipt_format": "ticket",
            "license_grace_days": "3"}
    r = c.post("/super/apariencia", data={**base, "logo": (BytesIO(payload), name)}, content_type="multipart/form-data")
    text = r.get_data(as_text=True)
    assert r.status_code == 200 and ("imagen válida" in text or "Formato no permitido" in text or "vacío" in text), text[-600:]
    assert not cfg.has_logo()


def test_logo_upload_rejects_oversize(app):
    with pytest.raises(BusinessError):
        cfg.save_logo(b"0" * (cfg.MAX_LOGO_BYTES + 1))


# =========================================================================== corregir transacciones
def test_edit_payment_updates_chain_and_audits(as_user):
    c = as_user("super")
    _, charge, p = _paid_charge()
    amount = p.amount
    r = c.post(f"/super/pagos/{p.id}/editar", data={
        "amount": str(amount), "method": "transfer", "reference": "TRX-9", "paid_at": "2026-03-02T10:15",
        "password": PASSWORD, "reason": REASON})
    assert r.status_code == 302
    db.session.refresh(p)
    assert p.method == "transfer" and p.reference == "TRX-9"
    assert payments.verify_integrity() == []
    a = db.session.scalar(select(AuditLog).where(AuditLog.action == "super.payment.update"))
    d = json.loads(a.details)
    assert d["before"]["method"] == "cash" and d["after"]["method"] == "transfer" and d["reason"] == REASON


def test_edit_requires_password_and_reason(as_user):
    c = as_user("super")
    _, _, p = _paid_charge()
    form = {"amount": str(p.amount), "method": "cash", "reference": "", "paid_at": "2026-03-02T10:15"}
    r = c.post(f"/super/pagos/{p.id}/editar", data={**form, "password": "incorrecta", "reason": REASON})
    assert r.status_code == 200 and "contraseña" in r.get_data(as_text=True)
    r = c.post(f"/super/pagos/{p.id}/editar", data={**form, "password": PASSWORD, "reason": "corto"})
    assert r.status_code == 200 and "motivo" in r.get_data(as_text=True)
    assert not db.session.scalar(select(AuditLog).where(AuditLog.action == "super.payment.update"))


def test_edit_payment_cannot_exceed_charge(as_user):
    c = as_user("super")
    _, charge, p = _paid_charge()
    r = c.post(f"/super/pagos/{p.id}/editar", data={
        "amount": str(charge.amount + 1), "method": "cash", "paid_at": "2026-03-02T10:15", "password": PASSWORD,
        "reason": REASON})
    assert r.status_code == 200 and "superaría" in r.get_data(as_text=True)


def test_edit_charge_amount_and_status(as_user):
    c = as_user("super")
    s, charge, p = _paid_charge()
    # no puede quedar por debajo de lo pagado
    r = c.post(f"/super/cobros/{charge.id}/editar", data={
        "amount": str(p.amount - 1), "concept": "x", "due_date": "2026-04-01", "password": PASSWORD, "reason": REASON})
    assert r.status_code == 200 and "menor a lo ya pagado" in r.get_data(as_text=True)
    r = c.post(f"/super/cobros/{charge.id}/editar", data={
        "amount": str(p.amount + 5000), "concept": "Concepto corregido", "due_date": "2026-04-01",
        "password": PASSWORD, "reason": REASON})
    assert r.status_code == 302
    db.session.refresh(charge)
    assert charge.amount == p.amount + 5000 and charge.concept == "Concepto corregido"
    assert charge.status == "pending" and charge.balance == 5000  # vuelve a quedar pendiente


def test_edit_session_recalculates_charge(as_user):
    c = as_user("super")
    s = access.register_entry("ZZZ111", user="guarda", kind="visitor", vehicle_type="car",
                              now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 2, 9, 0))
    old = charge.amount
    r = c.post(f"/super/movimientos/{s.id}/editar", data={
        "entry_at": "2026-03-02T08:00", "exit_at": "2026-03-02T11:00", "recalc": "1", "password": PASSWORD,
        "reason": REASON})
    assert r.status_code == 302
    db.session.refresh(charge)
    db.session.refresh(s)
    assert s.minutes == 180 and charge.amount > old
    r = c.post(f"/super/movimientos/{s.id}/editar", data={
        "entry_at": "2026-03-02T12:00", "exit_at": "2026-03-02T11:00", "password": PASSWORD, "reason": REASON})
    assert r.status_code == 200 and "anterior" in r.get_data(as_text=True)


def test_delete_payment_rechains_and_reopens_charge(as_user, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.transactions.backup.create_backup",
                        lambda: calls.append(1) or Path("copia.db"))
    c = as_user("super")
    _, c1, p1 = _paid_charge("XYZ789")
    _, c2, p2 = _paid_charge("MOT12A", again=True)
    r = c.post(f"/super/eliminar/payments/{p1.id}", data={"password": PASSWORD, "reason": REASON})
    assert r.status_code == 302 and calls == [1]
    assert db.session.get(Payment, p1.id) is None
    db.session.refresh(c1)
    assert c1.status == "pending" and c1.balance == c1.amount
    assert payments.verify_integrity() == []  # la cadena de los demás pagos sigue válida
    a = db.session.scalar(select(AuditLog).where(AuditLog.action == "super.payment.delete"))
    d = json.loads(a.details)
    assert d["before"]["amount"] == p1.amount and d["backup"] == "copia.db" and d["reason"] == REASON


def test_delete_requires_valid_credentials(as_user):
    c = as_user("super")
    _, charge, p = _paid_charge()
    for pw, why in [("mala", "contraseña"), (PASSWORD, "motivo")]:
        r = c.post(f"/super/eliminar/payments/{p.id}", data={"password": pw, "reason": "corto" if why == "motivo" else REASON})
        assert r.status_code == 200
        assert db.session.get(Payment, p.id) is not None
    # una GET nunca elimina
    c.get(f"/super/eliminar/payments/{p.id}")
    assert db.session.get(Payment, p.id) is not None


def test_delete_charge_removes_its_payments(as_user):
    c = as_user("super")
    _, charge, p = _paid_charge()
    cid, pid = charge.id, p.id
    r = c.post(f"/super/eliminar/charges/{cid}", data={"password": PASSWORD, "reason": REASON})
    assert r.status_code == 302
    db.session.expire_all()
    assert db.session.get(Charge, cid) is None and db.session.get(Payment, pid) is None
    assert payments.verify_integrity() == []


def test_delete_session_cascades_and_frees_space(as_user):
    c = as_user("super")
    s, charge, p = _paid_charge()
    open_s = access.register_entry("ABC123", user="guarda")
    code = open_s.space.code
    assert access.open_session_for("ABC123")
    assert c.post(f"/super/eliminar/sessions/{open_s.id}", data={"password": PASSWORD, "reason": REASON}).status_code == 302
    assert access.open_session_for("ABC123") is None  # se puede registrar el ingreso otra vez
    assert access.register_entry("ABC123", user="guarda").space.code == code
    sid, cid, pid = s.id, charge.id, p.id
    c.post(f"/super/eliminar/sessions/{sid}", data={"password": PASSWORD, "reason": REASON})
    db.session.expire_all()
    assert all(db.session.get(m, i) is None for m, i in [(AccessSession, sid), (Charge, cid), (Payment, pid)])


def test_wipe_all_requires_phrase_and_clears_transactions(as_user, monkeypatch):
    monkeypatch.setattr("app.services.transactions.backup.create_backup", lambda: Path("copia.db"))
    c = as_user("super")
    _paid_charge("XYZ789")
    _paid_charge("MOT12A", again=True)
    access.register_entry("ABC123", user="guarda")
    users_before = db.session.scalar(select(db.func.count(User.id)))
    res_before = db.session.scalar(select(db.func.count(Resident.id)))
    bad = c.post("/super/transacciones/borrar-todo", data={
        "phrase": "borrar todo", "password": PASSWORD, "reason": REASON})
    assert bad.status_code == 200 and db.session.scalar(select(db.func.count(Payment.id))) == 2
    wrong_pw = c.post("/super/transacciones/borrar-todo", data={
        "phrase": "BORRAR TODAS LAS TRANSACCIONES", "password": "mala", "reason": REASON})
    assert wrong_pw.status_code == 200 and db.session.scalar(select(db.func.count(Payment.id))) == 2
    ok = c.post("/super/transacciones/borrar-todo", data={
        "phrase": "BORRAR TODAS LAS TRANSACCIONES", "password": PASSWORD, "reason": REASON, "reset_counters": "1"})
    assert ok.status_code == 302
    db.session.expire_all()
    for m in (Payment, Charge, AccessSession):
        assert db.session.scalar(select(db.func.count(m.id))) == 0
    # se conserva lo maestro y la bitácora
    assert db.session.scalar(select(db.func.count(User.id))) == users_before
    assert db.session.scalar(select(db.func.count(Resident.id))) == res_before
    assert db.session.scalar(select(db.func.count(License.id))) == 1
    a = db.session.scalar(select(AuditLog).where(AuditLog.action == "super.wipe_all"))
    assert json.loads(a.details)["payments"] == 2
    assert payments.verify_integrity() == []
    # la numeración se reinició
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 5, 1, 8, 0))
    _, ch, _ = access.register_exit(s, user="guarda", now=local(2026, 5, 2, 20, 0))
    assert ch.number == "COB-000001"


def test_other_roles_cannot_modify_or_delete(as_user):
    _, charge, p = _paid_charge()
    for u in ("admin", "gerente", "conta", "guarda"):
        c = as_user(u)
        assert c.post(f"/super/eliminar/payments/{p.id}", data={"password": PASSWORD, "reason": REASON}).status_code == 403
        assert c.post("/super/transacciones/borrar-todo", data={
            "phrase": "BORRAR TODAS LAS TRANSACCIONES", "password": PASSWORD, "reason": REASON}).status_code == 403
        assert c.post(f"/super/pagos/{p.id}/editar", data={"amount": "1"}).status_code == 403
    assert db.session.get(Payment, p.id) is not None


# =========================================================================== mensualidades
def test_generate_monthly_is_idempotent_and_unique(as_user):
    period = monthly.current_period()
    res = monthly.generate(period)
    assert res["created"] == 1 and res["no_tariff"] == 0  # solo ABC123 tiene parqueadero privado asignado
    ch = db.session.scalar(select(Charge).where(Charge.kind == "monthly"))
    assert ch.amount == 120000 and ch.period == period and ch.plate == "ABC123" and ch.resident.full_name == "Ana Residente"
    again = monthly.generate(period)
    assert again == {"created": 0, "skipped": 1, "no_tariff": 0}
    assert db.session.scalar(select(db.func.count(Charge.id)).where(Charge.kind == "monthly")) == 1


def test_monthly_due_day_clamped_and_label(app):
    from app.models import Tariff
    tariff = db.session.scalar(select(Tariff).where(Tariff.kind == "monthly"))
    tariff.due_day = 28
    assert monthly.due_date_for_period("2027-02", tariff).day == 28
    tariff.due_day = None
    assert monthly.due_date_for_period("2027-02", tariff).day == monthly.DEFAULT_DUE_DAY
    assert monthly.period_label("2027-02") == "Febrero 2027"
    for bad in ("2027-13", "27-01", "", "2027/01", None):
        with pytest.raises(BusinessError):
            monthly.parse_period(bad)


def test_monthly_without_tariff_reported(app):
    from app.models import Tariff
    db.session.execute(Tariff.__table__.update().where(Tariff.kind == "monthly").values(active=False))
    db.session.commit()
    assert monthly.generate(monthly.current_period()) == {"created": 0, "skipped": 0, "no_tariff": 1}


def test_resident_exit_from_own_private_space_is_free(as_user):
    s = access.register_entry("ABC123", user="guarda", now=local(2026, 3, 2, 8, 0))
    assert s.space.code == "P-01" and s.space.category == "private"
    _, charge, liq = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))  # 36 h
    assert charge is None and liq.amount == 0 and liq.minutes == 36 * 60


def test_visitor_and_other_space_still_pay_by_time(as_user):
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))  # Beto no tiene privado
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))  # 36 h > gracia de residente
    assert charge is not None and charge.kind == "usage" and charge.amount > 0
    s = access.register_entry("QQQ999", user="guarda", kind="visitor", vehicle_type="car", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 2, 10, 0))
    assert charge.amount > 0


def test_overdue_monthly_warning_on_entry(as_user):
    period = "2020-01"  # vencida hace años
    monthly.generate(period)
    r = db.session.scalar(select(Resident).where(Resident.full_name == "Ana Residente"))
    assert len(monthly.overdue_for_resident(r.id)) == 1
    guard = as_user("guarda")
    html = guard.post("/accesos/entrada", data={"plate": "ABC123"}, follow_redirects=True).get_data(as_text=True)
    assert "mensualidad" in html.lower() and "vencid" in html.lower()
    assert db.session.scalar(select(AccessSession).where(AccessSession.plate == "ABC123")) is not None
    # al pagar deja de avisar
    ch = db.session.scalar(select(Charge).where(Charge.kind == "monthly"))
    payments.register_payment(ch.id, amount=None, method="cash", user="conta")
    assert monthly.overdue_for_resident(r.id) == []


def test_monthly_view_generate_and_collect(as_user):
    c = as_user("gerente")
    assert as_user("guarda").get("/mensualidades/").status_code == 403
    assert as_user("ana").get("/mensualidades/").status_code == 403
    html = c.get("/mensualidades/").get_data(as_text=True)
    assert "Ana Residente" in html and "Sin generar" in html
    r = c.post("/mensualidades/", data={"period": monthly.current_period()})
    assert r.status_code == 302
    ch = db.session.scalar(select(Charge).where(Charge.kind == "monthly"))
    assert ch is not None
    assert "Pendiente" in c.get("/mensualidades/").get_data(as_text=True)
    # cobro con comprobante
    acct = as_user("conta")
    r = acct.post(f"/pagos/cobro/{ch.id}", data={"method": "transfer", "reference": "TRX-1"})
    assert r.status_code == 302 and "/pagos/comprobante/" in r.headers["Location"]
    db.session.refresh(ch)
    assert ch.status == "paid"
    # periodo inválido no rompe
    assert c.get("/mensualidades/?period=basura").status_code == 200


def test_resident_portal_shows_monthly(as_user):
    monthly.generate(monthly.current_period())
    html = as_user("ana").get("/portal/cobros").get_data(as_text=True)
    assert "Mensualidad" in html
    assert "Mensualidad" not in as_user("beto").get("/portal/cobros").get_data(as_text=True)


def test_monthly_tariff_never_used_for_time(app):
    from app.services.tariffs import select_tariff
    t = select_tariff("resident", "car", local_today())
    assert t is not None and t.kind != "monthly"


# =========================================================================== comprobante imprimible
def _set(**kw):
    cfg.save({k: str(v) for k, v in kw.items()})
    db.session.commit()


def test_print_receipt_ticket_with_org_data(as_user):
    _set(org_nit="900.111.222-3", org_address="Cra 7 # 10-20", org_city="Bogotá", org_phone="3001112233",
         receipt_footer="Gracias por su pago", org_name="Conjunto Los Pinos")
    _, charge, p = _paid_charge()
    html = as_user("conta").get(f"/pagos/comprobante/{p.id}/imprimir").get_data(as_text=True)
    for text in ("900.111.222-3", "Cra 7 # 10-20", "Bogotá", "Gracias por su pago", "Conjunto Los Pinos", p.receipt_number,
                 "receipt-ticket.css", "data-print"):
        assert text in html, text
    assert "<script>" not in html and "onclick" not in html  # CSP: sin scripts ni eventos en línea
    assert "data-autoprint" not in html


def test_print_receipt_carta_and_autoprint(as_user):
    _set(receipt_format="carta", receipt_autoprint="1")
    _, charge, p = _paid_charge()
    conta = as_user("conta")
    html = conta.get(f"/pagos/comprobante/{p.id}/imprimir?print=1").get_data(as_text=True)
    assert "receipt-carta.css" in html and "data-autoprint" in html
    assert conta.get(f"/pagos/comprobante/{p.id}/imprimir").get_data(as_text=True).count("data-autoprint") == 0
    for css in ("receipt-carta.css", "receipt-ticket.css"):
        assert conta.get(f"/static/css/{css}").status_code == 200


def test_collect_redirects_to_print_view_when_autoprint(as_user):
    _set(receipt_autoprint="1")
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
    r = as_user("guarda").post(f"/pagos/cobro/{charge.id}", data={"method": "cash"})
    assert r.status_code == 302 and "/imprimir" in r.headers["Location"] and "print=1" in r.headers["Location"]


def test_receipt_page_has_print_button_and_pdf_formats(as_user):
    _, charge, p = _paid_charge()
    conta = as_user("conta")
    html = conta.get(f"/pagos/comprobante/{p.id}").get_data(as_text=True)
    assert "Imprimir" in html and f"/pagos/comprobante/{p.id}/imprimir" in html
    _set(receipt_format="ticket")
    t = conta.get(f"/pagos/comprobante/{p.id}.pdf")
    _set(receipt_format="carta")
    cpdf = conta.get(f"/pagos/comprobante/{p.id}.pdf")
    assert t.data.startswith(b"%PDF") and cpdf.data.startswith(b"%PDF") and t.data != cpdf.data


def test_voided_payment_receipt_marked(as_user):
    _, charge, p = _paid_charge()
    payments.void_payment(p.id, user=db.session.scalar(select(User).where(User.username == "admin")),
                          reason="Error de digitación")
    html = as_user("conta").get(f"/pagos/comprobante/{p.id}/imprimir").get_data(as_text=True)
    assert "ANULADO" in html


def test_portal_resident_prints_only_own_receipt(as_user):
    _, _, mine = _paid_charge("MOT12A")  # moto de Ana: paga por tiempo
    ana, beto = as_user("ana"), as_user("beto")
    assert ana.get(f"/portal/comprobante/{mine.id}/imprimir").status_code == 200
    assert beto.get(f"/portal/comprobante/{mine.id}/imprimir").status_code == 404
    assert beto.get(f"/portal/comprobante/{mine.id}.pdf").status_code == 404
    assert "Imprimir" in ana.get("/portal/pagos").get_data(as_text=True)


def test_guard_cannot_use_portal_print(as_user):
    _, _, p = _paid_charge()
    assert as_user("guarda").get(f"/portal/comprobante/{p.id}/imprimir").status_code == 403
