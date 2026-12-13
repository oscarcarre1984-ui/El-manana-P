"""Migración ligera del esquema para bases de datos creadas con versiones anteriores."""
from sqlalchemy import inspect, text

from .extensions import db


def _columns(insp, table):
    return {c["name"] for c in insp.get_columns(table)}


def upgrade_schema():
    insp = inspect(db.engine)
    tables = set(insp.get_table_names())
    with db.engine.begin() as conn:
        if "tariffs" in tables:
            cols = _columns(insp, "tariffs")
            for name in ("monthly_rate", "due_day"):
                if name not in cols:
                    conn.execute(text(f"ALTER TABLE tariffs ADD COLUMN {name} INTEGER"))
        if "charges" in tables:
            cols = _columns(insp, "charges")
            if "kind" not in cols:
                conn.execute(text("ALTER TABLE charges ADD COLUMN kind VARCHAR(10) NOT NULL DEFAULT 'usage'"))
            if "period" not in cols:
                conn.execute(text("ALTER TABLE charges ADD COLUMN period VARCHAR(7)"))
            if "space_id" not in cols:
                conn.execute(text("ALTER TABLE charges ADD COLUMN space_id INTEGER REFERENCES parking_spaces(id)"))
            conn.execute(text("DROP INDEX IF EXISTS uq_monthly_charge"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_monthly_charge ON charges (resident_id, space_id, period) "
                              "WHERE kind = 'monthly' AND status != 'void'"))
        if "users" in tables and db.engine.dialect.name == "sqlite":
            ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")).scalar()
            if ddl and "ck_user_role" in ddl:
                _rebuild_users(conn)
        _courtesy_license(conn, tables)


def _rebuild_users(conn):
    """El rol 'superusuario' no cabe en la restricción CHECK antigua; SQLite exige reconstruir la tabla."""
    from .models import User
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(users)"))]
    conn.execute(text("ALTER TABLE users RENAME TO users_old"))
    conn.execute(text("DROP INDEX IF EXISTS ix_users_username"))
    User.__table__.create(conn)
    names = ", ".join(cols)
    conn.execute(text(f"INSERT INTO users ({names}) SELECT {names} FROM users_old"))
    conn.execute(text("DROP TABLE users_old"))


def _courtesy_license(conn, tables):
    """Instalaciones existentes sin licencias: evita un bloqueo inmediato al actualizar (30 días de cortesía)."""
    from datetime import timedelta
    from .utils import local_today
    if "licenses" not in tables or "users" not in tables:
        return
    if conn.execute(text("SELECT COUNT(*) FROM licenses")).scalar():
        return
    if not conn.execute(text("SELECT COUNT(*) FROM users")).scalar():
        return
    today = local_today()
    conn.execute(text(
        "INSERT INTO licenses (name, starts_on, ends_on, status, notes, created_by, created_at, updated_at) "
        "VALUES ('Licencia de cortesía (migración)', :s, :e, 'active', 'Creada automáticamente al actualizar', "
        "'sistema', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"), {"s": today.isoformat(), "e": (today + timedelta(days=30)).isoformat()})
