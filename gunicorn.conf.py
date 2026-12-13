"""Configuración de gunicorn (producción y Cloud Run).

Escucha en HOST:PORT (ver config.server_bind). Cloud Run escala creando más instancias, por eso se usa 1 proceso
con varios hilos por contenedor; ajuste con WEB_CONCURRENCY y GUNICORN_THREADS.
"""
import os

from config import server_bind

_host, _port = server_bind()
bind = f"{_host}:{_port}"
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
threads = int(os.environ.get("GUNICORN_THREADS", "8"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 30
keepalive = 5
accesslog = "-"
errorlog = "-"
# /tmp en memoria: evita bloqueos de heartbeat cuando el sistema de archivos del contenedor es de solo lectura
worker_tmp_dir = "/dev/shm" if os.path.isdir("/dev/shm") else None
