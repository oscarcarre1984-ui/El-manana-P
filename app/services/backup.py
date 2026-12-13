"""Copias de seguridad de la base de datos (SQLite online backup) con rotación."""
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import current_app
from sqlalchemy.engine import make_url

from ..utils import BusinessError


def _sqlite_path() -> Path:
    url = make_url(current_app.config["SQLALCHEMY_DATABASE_URI"])
    if url.get_backend_name() != "sqlite" or not url.database:
        raise BusinessError("La copia automática solo aplica a SQLite. En PostgreSQL use pg_dump (ver README).")
    return Path(url.database)


def backup_dir() -> Path:
    d = Path(current_app.config["BACKUP_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    return d


def create_backup() -> Path:
    src_path = _sqlite_path()
    dest = backup_dir() / f"parqueaderos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    dest.chmod(0o600)
    for old in list_backups()[current_app.config["BACKUP_KEEP"]:]:
        old.unlink(missing_ok=True)
    return dest


def list_backups() -> list[Path]:
    return sorted(backup_dir().glob("parqueaderos_*.db"), reverse=True)
