"""Sincronización con Firestore (respaldo automático) usando un backend simulado: nunca se contacta a Firebase."""
import threading
from datetime import timedelta

import pytest
from click.testing import CliRunner
from sqlalchemy import select

import config as cfgmod
from app import create_app
from app.extensions import db
from app.models import AccessSession, AuditLog, Charge, Payment, Resident, Tariff, User, Vehicle
from app.services import access, payments
from app.services import firestore_sync as fs
from config import TestConfig
from tests.conftest import PASSWORD, local

REASON = "Corrección solicitada por la administración"


class FakeBackend:
    """Firestore en memoria: {colección: {id: datos}}."""

    def __init__(self, fail_times=0):
        self.data: dict[str, dict[str, dict]] = {}
        self.calls = 0
        self.fail_times = fail_times
        self.lock = threading.Lock()

    def apply(self, ops):
        with self.lock:
            self.calls += 1
            if self.fail_times > 0:
                self.fail_times -= 1
                raise ConnectionError("simulado")
            for op in ops:
                col = self.data.setdefault(op["collection"], {})
                if op["op"] == "set":
                    col[op["id"]] = op["data"]
                elif op["op"] == "delete":
                    col.pop(op["id"], None)
                elif op["op"] == "truncate":
                    col.clear()

    def list_ids(self, collection):
        return set(self.data.get(collection, {}))

    def ping(self, collection):
        return True


@pytest.fixture()
def mirror(app):
    backend = FakeBackend()
    sync = fs.FirestoreSync("t_", backend, fs.SyncWorker(backend, retries=2, base_delay=0))
    app.extensions["firestore_sync"] = sync
    yield sync
    sync.worker.drain(5)
    app.extensions["firestore_sync"] = None


def flush(sync):
    assert sync.worker.drain(5), "la cola de Firestore no se vació"


def docs(sync, table):
    return sync.backend.data.get(sync.collection(table), {})


# --------------------------------------------------------------------------- desactivado por defecto
def test_disabled_by_default_has_no_overhead(app):
    assert app.extensions["firestore_sync"] is None
    db.session.add(Resident(full_name="Sin Sync", tower="Z", unit="1"))
    db.session.commit()  # no falla ni intenta contactar a Firebase


def test_enabling_requires_project_id():
    class Bad(TestConfig):
        FIREBASE_SYNC_ENABLED = True
        FIREBASE_PROJECT_ID = ""
    with pytest.raises(RuntimeError, match="FIREBASE_PROJECT_ID"):
        create_app(Bad)


def test_enabling_rejects_missing_credentials_file(tmp_path):
    class Bad(TestConfig):
        FIREBASE_SYNC_ENABLED = True
        FIREBASE_PROJECT_ID = "demo-proyecto"
        FIREBASE_CREDENTIALS_PATH = str(tmp_path / "no-existe.json")
    with pytest.raises(RuntimeError, match="FIREBASE_CREDENTIALS_PATH"):
        create_app(Bad)


def test_enabled_with_adc_does_not_connect_at_startup():
    class Ok(TestConfig):
        FIREBASE_SYNC_ENABLED = True
        FIREBASE_PROJECT_ID = "demo-proyecto"
        FIREBASE_CREDENTIALS_PATH = ""
    app = create_app(Ok)
    assert app.extensions["firestore_sync"] is not None
    assert app.extensions["firestore_sync"].backend._client is None  # el cliente se crea en el primer uso


# --------------------------------------------------------------------------- crear / actualizar / eliminar
def test_create_update_delete_are_mirrored(mirror):
    r = Resident(full_name="Carla Nueva", tower="C", unit="303")
    db.session.add(r)
    db.session.commit()
    flush(mirror)
    doc = docs(mirror, "residents")[str(r.id)]
    assert doc["full_name"] == "Carla Nueva" and doc["unit"] == "303"

    r.full_name = "Carla Actualizada"
    db.session.commit()
    flush(mirror)
    assert docs(mirror, "residents")[str(r.id)]["full_name"] == "Carla Actualizada"

    rid = str(r.id)
    db.session.delete(r)
    db.session.commit()
    flush(mirror)
    assert rid not in docs(mirror, "residents")


def test_rollback_sends_nothing(mirror):
    before = dict(docs(mirror, "residents"))
    db.session.add(Resident(full_name="Fantasma", tower="F", unit="9"))
    db.session.flush()
    db.session.rollback()
    flush(mirror)
    assert docs(mirror, "residents") == before and mirror.backend.calls == 0


def test_business_flow_is_mirrored_end_to_end(mirror):
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
    p = payments.register_payment(charge.id, amount=None, method="cash", user="conta")
    flush(mirror)
    assert docs(mirror, "access_sessions")[str(s.id)]["plate"] == "XYZ789"
    assert docs(mirror, "access_sessions")[str(s.id)]["exit_at"] is not None
    ch = docs(mirror, "charges")[str(charge.id)]
    assert ch["amount"] == charge.amount and ch["status"] == "paid"
    pay = docs(mirror, "payments")[str(p.id)]
    assert pay["amount"] == p.amount and pay["record_hash"] == p.record_hash
    assert any(d["action"] == "access.entry" for d in docs(mirror, "audit_log").values())
    # la secuencia interna no se replica
    assert fs.EXCLUDED_TABLES == {"sequences"} and "sequences" not in {k[len("t_"):] for k in mirror.backend.data}


def test_dates_and_times_are_firestore_compatible(mirror):
    t = db.session.scalar(select(Tariff).where(Tariff.name == "Visitante auto"))
    t.hourly_rate = 3100
    db.session.commit()
    flush(mirror)
    d = docs(mirror, "tariffs")[str(t.id)]
    assert d["night_start"] == "22:00:00" and isinstance(d["night_start"], str)
    assert d["hourly_rate"] == 3100


# --------------------------------------------------------------------------- seguridad de los datos
def test_password_hash_is_never_replicated(mirror):
    u = User(username="nuevo", full_name="Nuevo", role="vigilante")
    u.set_password(PASSWORD)
    db.session.add(u)
    db.session.commit()
    flush(mirror)
    doc = docs(mirror, "users")[str(u.id)]
    assert "password_hash" not in doc and doc["username"] == "nuevo"
    assert all("password_hash" not in d for d in docs(mirror, "users").values())


def test_personal_data_travels_encrypted(mirror):
    r = db.session.scalar(select(Resident).where(Resident.full_name == "Ana Residente"))
    r.phone = "3009998877"
    r.email = "ana.privada@ejemplo.com"
    db.session.commit()
    flush(mirror)
    doc = docs(mirror, "residents")[str(r.id)]
    assert doc["phone"] != "3009998877" and doc["email"] != "ana.privada@ejemplo.com"
    assert doc["phone"].startswith("gAAAA") and doc["email"].startswith("gAAAA")  # token Fernet
    blob = repr(mirror.backend.data)
    assert "3009998877" not in blob and "ana.privada@ejemplo.com" not in blob


# --------------------------------------------------------------------------- borrados con SQL directo (súper usuario)
def test_super_user_delete_payment_removes_it_from_mirror(app, mirror, as_user, monkeypatch):
    monkeypatch.setattr("app.services.transactions._safety_backup", lambda: None)
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
    p = payments.register_payment(charge.id, amount=None, method="cash", user="conta")
    flush(mirror)
    pid = str(p.id)
    assert pid in docs(mirror, "payments")
    r = as_user("super").post(f"/super/eliminar/payments/{p.id}", data={"password": PASSWORD, "reason": REASON})
    assert r.status_code == 302
    flush(mirror)
    assert pid not in docs(mirror, "payments")
    assert docs(mirror, "charges")[str(charge.id)]["status"] == "pending"  # el cobro vuelve a quedar pendiente


def test_super_user_delete_session_cascades_in_mirror(mirror, as_user, monkeypatch):
    monkeypatch.setattr("app.services.transactions._safety_backup", lambda: None)
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
    payments.register_payment(charge.id, amount=None, method="cash", user="conta")
    flush(mirror)
    sid, cid = str(s.id), str(charge.id)
    as_user("super").post(f"/super/eliminar/sessions/{sid}", data={"password": PASSWORD, "reason": REASON})
    flush(mirror)
    assert sid not in docs(mirror, "access_sessions") and cid not in docs(mirror, "charges")
    assert not docs(mirror, "payments")


def test_wipe_all_truncates_transaction_collections(mirror, as_user, monkeypatch):
    monkeypatch.setattr("app.services.transactions._safety_backup", lambda: None)
    s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
    _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
    payments.register_payment(charge.id, amount=None, method="cash", user="conta")
    flush(mirror)
    assert docs(mirror, "payments") and docs(mirror, "charges") and docs(mirror, "access_sessions")
    residents_before = set(docs(mirror, "residents"))
    r = as_user("super").post("/super/transacciones/borrar-todo", data={
        "phrase": "BORRAR TODAS LAS TRANSACCIONES", "password": PASSWORD, "reason": REASON})
    assert r.status_code == 302
    flush(mirror)
    for table in ("payments", "charges", "access_sessions", "payment_intents"):
        assert docs(mirror, table) == {}
    assert set(docs(mirror, "residents")) == residents_before  # lo maestro se conserva


# --------------------------------------------------------------------------- resiliencia
def test_firestore_outage_never_breaks_business_operations(app):
    backend = FakeBackend(fail_times=10_000)
    sync = fs.FirestoreSync("t_", backend, fs.SyncWorker(backend, retries=2, base_delay=0))
    app.extensions["firestore_sync"] = sync
    try:
        s = access.register_entry("XYZ789", user="guarda", now=local(2026, 3, 2, 8, 0))
        _, charge, _ = access.register_exit(s, user="guarda", now=local(2026, 3, 3, 20, 0))
        payments.register_payment(charge.id, amount=None, method="cash", user="conta")
        flush(sync)
        assert sync.worker.stats["failed"] > 0 and sync.worker.stats["sent"] == 0
        assert db.session.get(Charge, charge.id).status == "paid"  # la base operativa quedó correcta
    finally:
        app.extensions["firestore_sync"] = None


def test_transient_failure_is_retried(app):
    backend = FakeBackend(fail_times=1)
    sync = fs.FirestoreSync("t_", backend, fs.SyncWorker(backend, retries=3, base_delay=0))
    app.extensions["firestore_sync"] = sync
    try:
        r = Resident(full_name="Reintento", tower="R", unit="1")
        db.session.add(r)
        db.session.commit()
        flush(sync)
        assert str(r.id) in docs(sync, "residents") and sync.worker.stats["failed"] == 0
        assert backend.calls == 2
    finally:
        app.extensions["firestore_sync"] = None


def test_preparation_error_does_not_break_commit(mirror, monkeypatch):
    monkeypatch.setattr(mirror, "upsert_op", lambda obj: (_ for _ in ()).throw(RuntimeError("boom")))
    r = Resident(full_name="Seguro", tower="S", unit="1")
    db.session.add(r)
    db.session.commit()  # no lanza
    assert db.session.get(Resident, r.id) is not None


def test_coalesce_keeps_last_state_and_order():
    ops = [{"op": "set", "collection": "c", "id": "1", "data": {"v": 1}},
           {"op": "set", "collection": "c", "id": "2", "data": {"v": 1}},
           {"op": "set", "collection": "c", "id": "1", "data": {"v": 2}},
           {"op": "delete", "collection": "c", "id": "2"}]
    out = fs.coalesce(ops)
    assert [(o["op"], o["id"]) for o in out] == [("set", "1"), ("delete", "2")] and out[0]["data"] == {"v": 2}
    out = fs.coalesce(ops + [{"op": "truncate", "collection": "c"}, {"op": "set", "collection": "c", "id": "9", "data": {}}])
    assert [o["op"] for o in out] == ["truncate", "set"]


def test_queue_overflow_is_counted_not_raised():
    backend = FakeBackend()
    w = fs.SyncWorker(backend, max_queue=1)
    w._ensure_thread = lambda: None  # sin hilo: la cola se llena
    w.submit([{"op": "delete", "collection": "c", "id": "1"}])
    w.submit([{"op": "delete", "collection": "c", "id": "2"}])
    assert w.stats["dropped"] == 1


# --------------------------------------------------------------------------- reconciliación y comandos
def test_sync_all_loads_everything_and_prune_removes_orphans(app, mirror):
    mirror.backend.data[mirror.collection("residents")] = {"999": {"full_name": "Huérfano"}}
    counts = mirror.sync_all(db.session, prune=True)
    assert counts["residents"] == db.session.scalar(select(db.func.count(Resident.id)))
    assert counts["vehicles"] == db.session.scalar(select(db.func.count(Vehicle.id)))
    assert "sequences" not in counts
    assert "999" not in docs(mirror, "residents") and len(docs(mirror, "residents")) == counts["residents"]
    assert all("password_hash" not in d for d in docs(mirror, "users").values())
    again = mirror.sync_all(db.session)  # idempotente
    assert again == counts


def test_cli_commands(app, mirror):
    runner = CliRunner()
    res = runner.invoke(app.cli, ["firestore-check"])
    assert res.exit_code == 0 and "correcta" in res.output
    res = runner.invoke(app.cli, ["firestore-sync", "--prune"])
    assert res.exit_code == 0 and "Listo:" in res.output and "residents" in res.output


def test_cli_reports_disabled(app):
    res = CliRunner().invoke(app.cli, ["firestore-check"])
    assert res.exit_code != 0 and "FIREBASE_SYNC_ENABLED" in res.output


# --------------------------------------------------------------------------- configuración HOST / PORT / prefijo
@pytest.mark.parametrize("host", ["0.0.0.0", "::", "", "*"])
def test_bind_rejects_all_interfaces(monkeypatch, host):
    monkeypatch.setenv("HOST", host)
    with pytest.raises(RuntimeError, match="HOST"):
        cfgmod.server_bind()


def test_bind_defaults_and_port(monkeypatch):
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert cfgmod.server_bind() == ("127.0.0.1", 5000)
    monkeypatch.setenv("PORT", "8080")
    monkeypatch.setenv("HOST", "127.0.0.1")
    assert cfgmod.server_bind() == ("127.0.0.1", 8080)


@pytest.mark.parametrize("port", ["abc", "0", "70000", "-1"])
def test_bind_rejects_bad_port(monkeypatch, port):
    monkeypatch.setenv("PORT", port)
    with pytest.raises(RuntimeError, match="PORT"):
        cfgmod.server_bind()


def test_bind_internal_uses_private_ip_never_wildcard(monkeypatch):
    monkeypatch.setenv("HOST", "internal")
    host, _ = cfgmod.server_bind()
    assert host not in ("0.0.0.0", "", "::")
    monkeypatch.setattr(cfgmod, "_internal_ip", lambda: "10.1.2.3")
    assert cfgmod.server_bind()[0] == "10.1.2.3"


@pytest.mark.parametrize("bad", ["a b", "x/y", "a" * 41, "ñ", "a.b"])
def test_collection_prefix_is_validated(monkeypatch, bad):
    monkeypatch.setenv("FIREBASE_COLLECTION_PREFIX", bad)
    with pytest.raises(RuntimeError, match="FIREBASE_COLLECTION_PREFIX"):
        cfgmod._prefix()


def test_require_env_secrets(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("REQUIRE_ENV_SECRETS", "1")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        cfgmod._load_secret_key()
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    assert cfgmod._load_secret_key() == "x" * 40


def test_proxy_fix_uses_forwarded_ip():
    class Behind(TestConfig):
        PROXY_FIX_HOPS = 1
    app = create_app(Behind)
    with app.app_context():
        db.create_all()
        c = app.test_client()
        c.get("/login", headers={"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https"},
              environ_overrides={"REMOTE_ADDR": "10.0.0.1"})
        c.post("/login", data={"username": "nadie", "password": "x"},
               headers={"X-Forwarded-For": "203.0.113.7"}, environ_overrides={"REMOTE_ADDR": "10.0.0.1"})
        ips = [a.ip for a in db.session.scalars(select(AuditLog)) if a.ip]
        assert ips and set(ips) == {"203.0.113.7"}
        db.drop_all()


# --------------------------------------------------------------------------- FirestoreBackend (cliente simulado)
class _Ref:
    def __init__(self, store, col, id_):
        self.store, self.col, self.id = store, col, id_

    def set(self, data, timeout=None):
        self.store.setdefault(self.col, {})[self.id] = data

    def delete(self):
        self.store.get(self.col, {}).pop(self.id, None)

    def get(self, timeout=None):
        exists = self.id in self.store.get(self.col, {})
        return type("Snap", (), {"exists": exists})()


class _Batch:
    def __init__(self, client):
        self.client, self.ops = client, []

    def set(self, ref, data):
        self.ops.append(("set", ref, data))

    def delete(self, ref):
        self.ops.append(("delete", ref, None))

    def commit(self, timeout=None):
        assert len(self.ops) <= 500, "Firestore limita cada lote a 500 operaciones"
        self.client.commits += 1
        for kind, ref, data in self.ops:
            ref.set(data) if kind == "set" else ref.delete()


class _Col:
    def __init__(self, client, name):
        self.client, self.name = client, name

    def document(self, id_):
        return _Ref(self.client.store, self.name, id_)

    def list_documents(self, page_size=None):
        return [_Ref(self.client.store, self.name, i) for i in list(self.client.store.get(self.name, {}))[:page_size]]


class _Client:
    def __init__(self):
        self.store, self.commits = {}, 0

    def batch(self):
        return _Batch(self)

    def collection(self, name):
        return _Col(self, name)


@pytest.fixture()
def real_backend():
    b = fs.FirestoreBackend("demo", "", 1.0)
    b._client = _Client()
    return b


def test_backend_splits_large_batches_under_the_500_limit(real_backend):
    ops = [{"op": "set", "collection": "c", "id": str(i), "data": {"i": i}} for i in range(1250)]
    real_backend.apply(ops)
    c = real_backend.client()
    assert len(c.store["c"]) == 1250 and c.commits == 4  # 400 + 400 + 400 + 50


def test_backend_truncate_empties_collection_in_pages(real_backend):
    real_backend.apply([{"op": "set", "collection": "c", "id": str(i), "data": {}} for i in range(1000)])
    real_backend.apply([{"op": "set", "collection": "otra", "id": "1", "data": {}}, {"op": "truncate", "collection": "c"}])
    c = real_backend.client()
    assert c.store["c"] == {} and "1" in c.store["otra"]


def test_backend_list_ids_and_ping_cleanup(real_backend, monkeypatch):
    real_backend.apply([{"op": "set", "collection": "c", "id": "a", "data": {}}])
    assert real_backend.list_ids("c") == {"a"}
    import firebase_admin.firestore as fb
    monkeypatch.setattr(fb, "SERVER_TIMESTAMP", "TS", raising=False)
    assert real_backend.ping("meta") is True
    assert "healthcheck" not in real_backend.client().store.get("meta", {})  # no deja basura


def test_backend_uses_service_account_file_or_adc(monkeypatch, tmp_path):
    import firebase_admin
    from firebase_admin import credentials
    used = {}
    monkeypatch.setattr(firebase_admin, "get_app", lambda name: (_ for _ in ()).throw(ValueError()))
    monkeypatch.setattr(firebase_admin, "initialize_app",
                        lambda cred, opts, name: used.update(cred=cred, opts=opts, name=name) or object())
    monkeypatch.setattr(credentials, "Certificate", lambda p: ("cert", p))
    monkeypatch.setattr(credentials, "ApplicationDefault", lambda: "adc")
    import firebase_admin.firestore as fb
    monkeypatch.setattr(fb, "client", lambda app=None: "cliente")
    assert fs.FirestoreBackend("p1", str(tmp_path / "k.json")).client() == "cliente"
    assert used["cred"] == ("cert", str(tmp_path / "k.json")) and used["opts"] == {"projectId": "p1"}
    assert fs.FirestoreBackend("p2", "").client() == "cliente" and used["cred"] == "adc"
