"""Configuración de la aplicación. Los secretos se leen del entorno, nunca del código."""
import os
import re
import secrets
import socket
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"

try:  # .env solo para desarrollo local; en producción las variables vienen del entorno / gestor de secretos
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=False)
except ImportError:  # python-dotenv es opcional
    pass


def _env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on", "si", "sí")


def _require_env_secrets() -> bool:
    return _env_bool("REQUIRE_ENV_SECRETS", False)


def _load_secret_key() -> str:
    """SECRET_KEY desde el entorno; si no existe se genera y persiste (0600) en instance/ (solo desarrollo)."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    if _require_env_secrets():
        raise RuntimeError("Falta SECRET_KEY. En contenedores/producción defínala en el entorno (Secret Manager).")
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    key_file = INSTANCE_DIR / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    return key_file.read_text().strip()


def _load_field_key() -> bytes:
    """Clave Fernet para cifrar datos personales en reposo (env FIELD_ENCRYPTION_KEY o archivo 0600)."""
    env_key = os.environ.get("FIELD_ENCRYPTION_KEY")
    if env_key:
        return env_key.encode()
    if _require_env_secrets():
        raise RuntimeError("Falta FIELD_ENCRYPTION_KEY. En contenedores/producción defínala en el entorno.")
    from cryptography.fernet import Fernet

    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    key_file = INSTANCE_DIR / "field_key"
    if not key_file.exists():
        key_file.write_bytes(Fernet.generate_key())
        key_file.chmod(0o600)
    return key_file.read_bytes().strip()


def _internal_ip() -> str:
    """IP privada de la interfaz del contenedor (no envía paquetes: UDP connect solo selecciona la ruta)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())
    finally:
        s.close()


def server_bind() -> tuple[str, int]:
    """(host, puerto) del servidor según HOST y PORT.

    * HOST por defecto: 127.0.0.1 (solo local).
    * HOST=internal: IP privada del contenedor (Cloud Run, Kubernetes).
    * Por política de seguridad se rechaza 0.0.0.0 / :: / vacío (servicio expuesto en todas las interfaces).
    """
    host = os.environ.get("HOST", "127.0.0.1").strip()
    if host.lower() == "internal":
        host = _internal_ip()
    if host in ("", "0.0.0.0", "::", "[::]", "*"):
        raise RuntimeError("HOST no puede ser 0.0.0.0 ni vacío (política de seguridad). Use 127.0.0.1, una IP "
                           "interna específica o HOST=internal.")
    try:
        port = int(os.environ.get("PORT", "5000"))
    except ValueError:
        raise RuntimeError("PORT debe ser un número entero.") from None
    if not 1 <= port <= 65535:
        raise RuntimeError("PORT fuera de rango (1-65535).")
    return host, port


def _prefix() -> str:
    value = os.environ.get("FIREBASE_COLLECTION_PREFIX", "parqueaderos_")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{0,40}", value):
        raise RuntimeError("FIREBASE_COLLECTION_PREFIX solo admite letras, números, guion y guion bajo (máx. 40).")
    return value


class Config:
    SECRET_KEY = _load_secret_key()
    FIELD_ENCRYPTION_KEY = _load_field_key()
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", f"sqlite:///{INSTANCE_DIR / 'parqueaderos.db'}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    TIMEZONE = os.environ.get("APP_TIMEZONE", "America/Bogota")
    BACKUP_DIR = os.environ.get("BACKUP_DIR", str(BASE_DIR / "backups"))
    BACKUP_KEEP = int(os.environ.get("BACKUP_KEEP", "14"))
    BRANDING_DIR = os.environ.get("BRANDING_DIR", str(INSTANCE_DIR / "branding"))

    # Sesión y cookies
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FORCE_HTTPS", "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=int(os.environ.get("SESSION_MINUTES", "30")))
    SESSION_REFRESH_EACH_REQUEST = True
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    WTF_CSRF_TIME_LIMIT = None

    # Detrás de un proxy (Cloud Run = 1 salto): confía en X-Forwarded-For/Proto/Host. 0 = no confiar en ninguno.
    PROXY_FIX_HOPS = int(os.environ.get("PROXY_FIX_HOPS", "0"))

    # Bloqueo por intentos fallidos
    MAX_FAILED_LOGINS = 5
    LOCKOUT_MINUTES = 15

    # Integraciones futuras (deshabilitadas si no se configuran)
    DEVICE_API_KEY_SHA256 = os.environ.get("DEVICE_API_KEY_SHA256", "")  # LPR / QR / barreras
    PAYMENT_WEBHOOK_SECRET = os.environ.get("PAYMENT_WEBHOOK_SECRET", "")  # pasarela de pagos

    # Respaldo/sincronización en Firebase Cloud Firestore (servidor → Firestore con firebase-admin)
    FIREBASE_SYNC_ENABLED = _env_bool("FIREBASE_SYNC_ENABLED", False)
    FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "")
    FIREBASE_CREDENTIALS_PATH = os.environ.get("FIREBASE_CREDENTIALS_PATH", "")  # vacío = credenciales por defecto (ADC)
    FIREBASE_COLLECTION_PREFIX = _prefix()
    FIREBASE_TIMEOUT_SECONDS = float(os.environ.get("FIREBASE_TIMEOUT_SECONDS", "5"))

    PER_PAGE = 25


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-only-key"
    BACKUP_DIR = "/tmp/parqueaderos_test_backups"
    BRANDING_DIR = "/tmp/parqueaderos_test_branding"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    SESSION_COOKIE_SECURE = False
    PROXY_FIX_HOPS = 0
    FIREBASE_SYNC_ENABLED = False  # las pruebas nunca contactan a Firebase (un .env local no debe afectarlas)
