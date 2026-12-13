import logging
import os
import sqlite3

from flask import Flask, jsonify, render_template, request
from flask_login import current_user
from sqlalchemy import event
from sqlalchemy.engine import Engine

from config import INSTANCE_DIR, Config
from . import constants as C
from . import utils
from .extensions import csrf, db, login_manager


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    if isinstance(dbapi_conn, sqlite3.Connection):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()


def create_app(config_object=Config) -> Flask:
    app = Flask(__name__, instance_path=str(INSTANCE_DIR))
    app.config.from_object(config_object)
    os.makedirs(app.instance_path, exist_ok=True)
    os.chmod(app.instance_path, 0o700)  # la BD y las claves solo las lee el usuario del servicio
    if app.config.get("PROXY_FIX_HOPS", 0) > 0:  # detrás de Cloud Run / proxy inverso: IP y esquema reales del cliente
        from werkzeug.middleware.proxy_fix import ProxyFix
        n = app.config["PROXY_FIX_HOPS"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)

    logging.basicConfig(level=logging.INFO, format='{"time":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Inicie sesión para continuar."
    login_manager.login_message_category = "warning"

    from . import models  # noqa: F401  (registra los modelos)
    from .views import register_blueprints
    register_blueprints(app)
    from .services import firestore_sync
    firestore_sync.init_app(app)
    _register_template_helpers(app)
    _register_hooks(app)
    _register_errors(app)
    _register_cli(app)

    with app.app_context():
        db.create_all()
        from .migrate import upgrade_schema
        upgrade_schema()
    return app


def _register_template_helpers(app: Flask):
    app.jinja_env.filters.update(money=utils.fmt_money, dt=utils.fmt_dt, date=utils.fmt_date,
                                 minutes=utils.fmt_minutes)
    app.jinja_env.globals.update(C=C)

    @app.context_processor
    def inject():
        from .services import license as lic
        from .services import settings as cfg
        st = cfg.all_settings()
        return {"can": (lambda p: current_user.is_authenticated and current_user.can(p)),
                "org_name": st["org_name"], "app_name": st["app_name"], "brand": st,
                "has_logo": cfg.has_logo(), "license_state": lic.current()}


# Rutas que siguen disponibles con la licencia vencida (para poder iniciar sesión y renovarla)
_LICENSE_OPEN = {"static", "auth.login", "auth.logout", "pwa.manifest", "pwa.service_worker", "pwa.offline",
                 "main.index", "branding.logo", "branding.theme", "super.license_blocked", "api.payment_webhook"}


def _register_hooks(app: Flask):
    @app.before_request
    def enforce_license():
        from flask import redirect, url_for
        from . import constants as C
        from .services import license as lic
        if request.endpoint is None or request.endpoint in _LICENSE_OPEN or request.endpoint.startswith("super."):
            return None
        if current_user.is_authenticated and current_user.role == C.ROLE_SUPER:
            return None  # el súper usuario nunca se bloquea: es quien renueva
        if not lic.current().blocked:
            return None
        if request.path.startswith("/api/"):
            return jsonify(error="Licencia de uso vencida"), 402
        return redirect(url_for("super.license_blocked"))

    @app.after_request
    def security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "no-store"
        return resp


def _register_errors(app: Flask):
    def wants_json():
        return request.path.startswith("/api/")

    def handler(code, title, text):
        def _h(err):
            if wants_json():
                return jsonify(error=text), code
            return render_template("errors/error.html", code=code, title=title, text=text), code
        return _h

    app.register_error_handler(400, handler(400, "Solicitud inválida", "La solicitud no es válida o la sesión del formulario expiró."))
    app.register_error_handler(403, handler(403, "Acceso denegado", "No tiene permisos para acceder a este recurso."))
    app.register_error_handler(404, handler(404, "No encontrado", "El recurso solicitado no existe."))
    app.register_error_handler(405, handler(405, "Método no permitido", "La operación solicitada no está permitida."))

    @app.errorhandler(500)
    def internal(err):
        db.session.rollback()
        app.logger.error("Error interno no controlado", exc_info=err.original_exception if hasattr(err, "original_exception") else err)
        if wants_json():
            return jsonify(error="Error interno"), 500
        return render_template("errors/error.html", code=500, title="Error del sistema",
                               text="Ocurrió un error inesperado. El incidente quedó registrado."), 500


def _register_cli(app: Flask):
    import click

    @app.cli.command("init-db")
    def init_db():
        """Crea las tablas."""
        db.create_all()
        click.echo("Base de datos lista.")

    @app.cli.command("seed")
    @click.option("--reset", is_flag=True, help="Borra todo y recarga los datos de prueba.")
    def seed(reset):
        """Carga datos de prueba."""
        from .seed import seed_demo
        seed_demo(reset=reset)
        click.echo("Datos de prueba cargados.")

    @app.cli.command("create-admin")
    @click.argument("username")
    @click.password_option()
    def create_admin(username, password):
        """Crea un administrador general."""
        from .models import User
        from .security import validate_password_strength
        err = validate_password_strength(password)
        if err:
            raise click.ClickException(err)
        u = User(username=username.lower(), full_name="Administrador general", role=C.ROLE_ADMIN)
        u.set_password(password)
        db.session.add(u)
        db.session.commit()
        click.echo("Administrador creado.")

    @app.cli.command("create-superuser")
    @click.argument("username")
    @click.password_option(envvar="SUPERUSER_PASSWORD")
    @click.option("--license-months", default=12, show_default=True, type=click.IntRange(0, 120),
                  help="Crea una licencia inicial de N meses si no existe ninguna (0 = no crear).")
    def create_superuser(username, password, license_months):
        """Crea un súper usuario (gestiona licencias, apariencia y transacciones) y una licencia inicial."""
        from datetime import timedelta
        from sqlalchemy import select
        from .models import License, User
        from .security import validate_password_strength
        from .utils import local_today
        err = validate_password_strength(password)
        if err:
            raise click.ClickException(err)
        if db.session.scalar(select(User.id).where(User.username == username.lower())):
            raise click.ClickException("Ese usuario ya existe.")
        u = User(username=username.lower(), full_name="Súper usuario", role=C.ROLE_SUPER)
        u.set_password(password)
        db.session.add(u)
        if license_months and not db.session.scalar(select(License.id).limit(1)):
            today = local_today()
            db.session.add(License(name="Licencia inicial", starts_on=today, ends_on=today + timedelta(days=30 * license_months),
                                   created_by="sistema", notes="Creada con create-superuser."))
        db.session.commit()
        click.echo("Súper usuario creado." + (" Licencia inicial registrada." if license_months else ""))

    @app.cli.command("backup")
    def backup():
        """Genera una copia de seguridad de la base de datos."""
        from .services.backup import create_backup
        click.echo(f"Copia creada: {create_backup()}")

    @app.cli.command("firestore-check")
    def firestore_check():
        """Prueba la conexión con Firestore (escribe, lee y borra un documento de prueba)."""
        from .services.firestore_sync import get_sync
        st = get_sync()
        if st is None:
            raise click.ClickException("Firestore está desactivado: defina FIREBASE_SYNC_ENABLED=1 y FIREBASE_PROJECT_ID.")
        try:
            ok = st.check()
        except Exception as exc:
            raise click.ClickException(f"No se pudo conectar con Firestore: {type(exc).__name__}: {exc}")
        click.echo("Conexión con Firestore correcta." if ok else "Firestore respondió pero la lectura de prueba falló.")

    @app.cli.command("firestore-sync")
    @click.option("--prune", is_flag=True, help="Elimina de Firestore los documentos que ya no existen en la base operativa.")
    def firestore_sync_cmd(prune):
        """Reconcilia TODA la base operativa hacia Firestore (carga inicial o recuperación tras una falla)."""
        from .services.firestore_sync import get_sync
        st = get_sync()
        if st is None:
            raise click.ClickException("Firestore está desactivado: defina FIREBASE_SYNC_ENABLED=1 y FIREBASE_PROJECT_ID.")
        click.echo("Sincronizando con Firestore…")
        try:
            counts = st.sync_all(db.session, prune=prune, progress=click.echo)
        except Exception as exc:
            raise click.ClickException(f"Falló la sincronización: {type(exc).__name__}: {exc}")
        click.echo(f"Listo: {sum(counts.values())} documentos en {len(counts)} colecciones.")

    @app.cli.command("verify-integrity")
    def verify():
        """Verifica la cadena de integridad de los pagos."""
        from .services.payments import verify_integrity
        problems = verify_integrity()
        click.echo("OK: sin alteraciones." if not problems else "\n".join(problems))
