"""Punto de entrada.

Desarrollo:   flask --app run run                       (escucha solo en 127.0.0.1:5000)
              python run.py                             (usa HOST y PORT del entorno)
Producción:   gunicorn -c gunicorn.conf.py run:app      (usa HOST y PORT; ver README y Dockerfile)

HOST  (por defecto 127.0.0.1)  interfaz de escucha. "internal" = IP privada del contenedor (Cloud Run).
PORT  (por defecto 5000)       Cloud Run lo inyecta automáticamente (normalmente 8080).
"""
from app import create_app
from config import server_bind

app = create_app()

if __name__ == "__main__":
    host, port = server_bind()
    app.run(host=host, port=port, debug=False)
