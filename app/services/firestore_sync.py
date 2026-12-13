"""Respaldo y sincronización automática hacia Firebase Cloud Firestore.

Diseño
------
* La base relacional (SQLite/PostgreSQL) sigue siendo la base operativa. Firestore es un **espejo de solo escritura**.
* Se escucha la sesión de SQLAlchemy: `after_flush` captura altas, cambios y bajas; `after_commit` las entrega a un
  hilo en segundo plano que escribe en Firestore con `firebase-admin` (reintentos con espera creciente).
  Si la transacción se revierte (`after_rollback`) no se envía nada.
* **Nunca** se interrumpe una operación de negocio por un fallo de Firebase: los errores se registran y el comando
  `flask --app run firestore-sync` reconcilia todo desde la base operativa.
* Los borrados masivos con sentencias SQL directas (módulo del súper usuario) no pasan por el ORM; se registran con
  `track_delete` / `track_truncate`.
* Seguridad: solo el servidor usa credenciales (Admin SDK). `password_hash` no se envía y los campos cifrados
  (teléfono, correo) viajan **cifrados** con la misma clave Fernet de la aplicación.
* Una colección por tabla: `<FIREBASE_COLLECTION_PREFIX><tabla>`; el ID del documento es la clave primaria.
"""
import atexit
import itertools
import logging
import os
import queue
import threading
import time
import weakref
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path

from flask import current_app, has_app_context
from sqlalchemy import event, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from ..extensions import db
from ..models import EncryptedString

log = logging.getLogger("parqueaderos.firestore")

# Contador interno actualizado con SQL directo (UPDATE ... RETURNING): se reconstruye desde los datos, no se replica.
EXCLUDED_TABLES = {"sequences"}
# Nunca salen del servidor: los hashes de contraseña no se replican a servicios externos.
EXCLUDED_COLUMNS = {"users": {"password_hash"}}
BATCH_SIZE = 400  # Firestore admite hasta 500 operaciones por lote
_KEY = "firestore_pending"
_WORKERS: "weakref.WeakSet[SyncWorker]" = weakref.WeakSet()


# --------------------------------------------------------------------------- serialización
def _to_firestore(value):
    if isinstance(value, datetime):
        return value  # sin zona = UTC (así se guarda en la BD)
    if isinstance(value, (date, dtime)):
        return value.isoformat()  # Firestore no tiene tipos fecha/hora sueltos
    return value


def table_of(obj) -> str | None:
    mapper = sa_inspect(type(obj), raiseerr=False)
    return mapper.local_table.name if mapper is not None else None


def row_data(obj) -> dict:
    """Columnas del registro listas para Firestore (sin secretos; datos personales cifrados)."""
    mapper = sa_inspect(type(obj))
    skip = EXCLUDED_COLUMNS.get(mapper.local_table.name, ())
    data = {}
    for attr in mapper.column_attrs:
        col = attr.columns[0]
        if col.name in skip:
            continue
        value = getattr(obj, attr.key)
        if value and isinstance(col.type, EncryptedString):
            value = col.type.process_bind_param(value, None)
        data[col.name] = _to_firestore(value)
    return data


def row_id(obj) -> str:
    return "_".join(str(p) for p in sa_inspect(type(obj)).primary_key_from_instance(obj))


# --------------------------------------------------------------------------- backend Firestore
class FirestoreBackend:
    """Acceso a Firestore con el Admin SDK. El cliente se crea en el primer uso (no al arrancar)."""

    APP_NAME = "parqueaderos-sync"

    def __init__(self, project_id: str, credentials_path: str = "", timeout: float = 5.0):
        self.project_id, self.credentials_path, self.timeout = project_id, credentials_path, timeout
        self._client = None
        self._lock = threading.Lock()

    def client(self):
        with self._lock:
            if self._client is None:
                import firebase_admin
                from firebase_admin import credentials, firestore
                try:
                    fb_app = firebase_admin.get_app(self.APP_NAME)
                except ValueError:
                    # Sin ruta: credenciales por defecto del entorno (cuenta de servicio de Cloud Run / gcloud ADC)
                    cred = (credentials.Certificate(self.credentials_path) if self.credentials_path
                            else credentials.ApplicationDefault())
                    fb_app = firebase_admin.initialize_app(cred, {"projectId": self.project_id}, name=self.APP_NAME)
                self._client = firestore.client(app=fb_app)
            return self._client

    def apply(self, ops: list[dict]):
        client = self.client()
        batch, n = client.batch(), 0
        for op in ops:
            if op["op"] == "truncate":
                if n:
                    batch.commit(timeout=self.timeout)
                    batch, n = client.batch(), 0
                self._truncate(client, op["collection"])
                continue
            ref = client.collection(op["collection"]).document(op["id"])
            batch.set(ref, op["data"]) if op["op"] == "set" else batch.delete(ref)
            n += 1
            if n >= BATCH_SIZE:
                batch.commit(timeout=self.timeout)
                batch, n = client.batch(), 0
        if n:
            batch.commit(timeout=self.timeout)

    def _truncate(self, client, collection: str):
        col = client.collection(collection)
        while True:
            refs = list(itertools.islice(col.list_documents(page_size=BATCH_SIZE), BATCH_SIZE))
            if not refs:
                return
            batch = client.batch()
            for r in refs:
                batch.delete(r)
            batch.commit(timeout=self.timeout * 4)

    def list_ids(self, collection: str) -> set[str]:
        return {r.id for r in self.client().collection(collection).list_documents(page_size=BATCH_SIZE)}

    def ping(self, collection: str) -> bool:
        """Escribe, lee y borra un documento de prueba. Lanza excepción si algo falla."""
        from firebase_admin import firestore
        ref = self.client().collection(collection).document("healthcheck")
        ref.set({"checked_at": firestore.SERVER_TIMESTAMP}, timeout=self.timeout)
        ok = ref.get(timeout=self.timeout).exists
        ref.delete()
        return ok


# --------------------------------------------------------------------------- hilo de envío
def coalesce(ops: list[dict]) -> list[dict]:
    """Deja la última operación por documento y respeta el orden; `truncate` descarta lo anterior de esa colección."""
    out: dict[tuple, dict] = {}
    for op in ops:
        if op["op"] == "truncate":
            for k in [k for k in out if k[0] == op["collection"]]:
                del out[k]
            out[(op["collection"], None)] = op
        else:
            key = (op["collection"], op["id"])
            out.pop(key, None)  # reinsertar al final conserva el orden causal
            out[key] = op
    return list(out.values())


class SyncWorker:
    def __init__(self, backend, retries: int = 3, base_delay: float = 1.0, max_queue: int = 10000):
        self.backend, self.retries, self.base_delay = backend, retries, base_delay
        self.q: queue.Queue = queue.Queue(maxsize=max_queue)
        self.stats = {"sent": 0, "failed": 0, "dropped": 0}
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        _WORKERS.add(self)

    def submit(self, ops: list[dict]):
        if not ops:
            return
        self._ensure_thread()
        try:
            self.q.put_nowait(ops)
        except queue.Full:
            self.stats["dropped"] += len(ops)
            log.error("Cola de Firestore llena: %d operaciones descartadas. Ejecute 'flask --app run firestore-sync'.",
                      len(ops))

    def _ensure_thread(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="firestore-sync", daemon=True)
                self._thread.start()

    def _run(self):
        while True:
            chunks = [self.q.get()]
            try:
                while sum(len(c) for c in chunks) < 2000:
                    chunks.append(self.q.get_nowait())
            except queue.Empty:
                pass
            try:
                self._send(coalesce([op for c in chunks for op in c]))
            except Exception:  # el hilo nunca debe morir
                log.exception("Error inesperado en el hilo de sincronización con Firestore")
            finally:
                for _ in chunks:
                    self.q.task_done()

    def _send(self, ops: list[dict]):
        for attempt in range(1, self.retries + 1):
            try:
                self.backend.apply(ops)
                self.stats["sent"] += len(ops)
                return
            except Exception as exc:  # red, permisos, cuota…
                log.warning("Firestore: intento %d/%d falló (%s)", attempt, self.retries, type(exc).__name__)
                if attempt < self.retries:
                    time.sleep(self.base_delay * 2 ** (attempt - 1))
        self.stats["failed"] += len(ops)
        log.error("Firestore no recibió %d operaciones. Ejecute 'flask --app run firestore-sync' para reconciliar.",
                  len(ops))

    def drain(self, timeout: float = 10.0) -> bool:
        """Espera a que se vacíe la cola (pruebas y apagado ordenado)."""
        deadline = time.monotonic() + timeout
        while self.q.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        return not self.q.unfinished_tasks


@atexit.register
def _drain_all():
    for w in list(_WORKERS):
        w.drain(5)


# --------------------------------------------------------------------------- estado por aplicación
class FirestoreSync:
    def __init__(self, prefix: str, backend, worker: SyncWorker | None = None):
        self.prefix, self.backend = prefix, backend
        self.worker = worker or SyncWorker(backend)

    def collection(self, table: str) -> str:
        return f"{self.prefix}{table}"

    def upsert_op(self, obj) -> dict | None:
        table = table_of(obj)
        if not table or table in EXCLUDED_TABLES:
            return None
        return {"op": "set", "collection": self.collection(table), "id": row_id(obj), "data": row_data(obj)}

    def delete_op(self, obj) -> dict | None:
        table = table_of(obj)
        if not table or table in EXCLUDED_TABLES:
            return None
        return {"op": "delete", "collection": self.collection(table), "id": row_id(obj)}

    def sync_all(self, session, prune: bool = False, progress=None) -> dict[str, int]:
        """Reconciliación completa desde la base operativa hacia Firestore (idempotente)."""
        counts = {}
        for mapper in sorted(db.Model.registry.mappers, key=lambda m: m.local_table.name):
            table = mapper.local_table.name
            if table in EXCLUDED_TABLES:
                continue
            ops, ids, total = [], set(), 0
            stmt = select(mapper.class_).execution_options(yield_per=500)
            for obj in session.execute(stmt).scalars():
                op = self.upsert_op(obj)
                ops.append(op)
                ids.add(op["id"])
                total += 1
                if len(ops) >= BATCH_SIZE:
                    self.backend.apply(ops)
                    ops = []
            if ops:
                self.backend.apply(ops)
            if prune:
                col = self.collection(table)
                stale = self.backend.list_ids(col) - ids
                self.backend.apply([{"op": "delete", "collection": col, "id": i} for i in stale])
                if stale and progress:
                    progress(f"  {table}: {len(stale)} documento(s) sobrante(s) eliminado(s)")
            counts[table] = total
            if progress:
                progress(f"  {table}: {total}")
        return counts

    def check(self) -> bool:
        return self.backend.ping(self.collection("meta"))


def init_app(app):
    """Activa la sincronización si FIREBASE_SYNC_ENABLED=1. Una configuración incompleta impide el arranque."""
    cfg = app.config
    app.extensions["firestore_sync"] = None
    if not cfg.get("FIREBASE_SYNC_ENABLED"):
        return None
    problems = []
    if not cfg.get("FIREBASE_PROJECT_ID"):
        problems.append("falta FIREBASE_PROJECT_ID")
    path = cfg.get("FIREBASE_CREDENTIALS_PATH")
    if path and not Path(path).is_file():
        problems.append("FIREBASE_CREDENTIALS_PATH no apunta a un archivo existente")
    if problems:
        raise RuntimeError("FIREBASE_SYNC_ENABLED=1 pero la configuración es incompleta: " + "; ".join(problems))
    backend = FirestoreBackend(cfg["FIREBASE_PROJECT_ID"], path or "", cfg.get("FIREBASE_TIMEOUT_SECONDS", 5.0))
    app.extensions["firestore_sync"] = FirestoreSync(cfg.get("FIREBASE_COLLECTION_PREFIX", ""), backend)
    log.info("Sincronización con Firestore activa (proyecto %s, prefijo '%s')", cfg["FIREBASE_PROJECT_ID"],
             cfg.get("FIREBASE_COLLECTION_PREFIX", ""))
    return app.extensions["firestore_sync"]


def get_sync() -> "FirestoreSync | None":
    return current_app.extensions.get("firestore_sync") if has_app_context() else None


# --------------------------------------------------------------------------- registro explícito (SQL directo)
def track_delete(model, ids, session=None):
    """Registrar bajas hechas con `delete(...)` de SQLAlchemy Core, que el ORM no detecta."""
    st = get_sync()
    table = model.__table__.name
    if st is None or table in EXCLUDED_TABLES:
        return
    pend = (session or db.session).info.setdefault(_KEY, [])
    pend.extend({"op": "delete", "collection": st.collection(table), "id": str(i)} for i in ids)


def track_truncate(*models, session=None):
    st = get_sync()
    if st is None:
        return
    pend = (session or db.session).info.setdefault(_KEY, [])
    for m in models:
        if m.__table__.name not in EXCLUDED_TABLES:
            pend.append({"op": "truncate", "collection": st.collection(m.__table__.name)})


# --------------------------------------------------------------------------- escuchas de la sesión (globales)
@event.listens_for(Session, "after_flush")
def _after_flush(session, _ctx):
    st = get_sync()
    if st is None:
        return
    try:
        pend = session.info.setdefault(_KEY, [])
        for obj in session.new:
            pend.append(st.upsert_op(obj))
        for obj in session.dirty:
            if session.is_modified(obj, include_collections=False):
                pend.append(st.upsert_op(obj))
        for obj in session.deleted:
            pend.append(st.delete_op(obj))
        pend[:] = [op for op in pend if op]
    except Exception:  # un fallo del respaldo jamás debe romper la operación de negocio
        log.exception("No se pudo preparar el registro para Firestore; use 'flask --app run firestore-sync'")


@event.listens_for(Session, "after_commit")
def _after_commit(session):
    ops = session.info.pop(_KEY, None)
    if not ops:
        return
    st = get_sync()
    if st is not None:
        st.worker.submit(ops)


@event.listens_for(Session, "after_rollback")
def _after_rollback(session):
    session.info.pop(_KEY, None)
