"""PWA: manifiesto, service worker (en la raíz para controlar todo el sitio) y pantalla sin conexión."""
from flask import Blueprint, jsonify, make_response, render_template

bp = Blueprint("pwa", __name__)

# Subir la versión invalida la caché del service worker en los dispositivos
SW_VERSION = "v2"
PRECACHE = [
    "/static/css/app.css", "/static/js/app.js", "/static/js/chart.umd.min.js",
    "/static/icons/icon-192.png", "/static/icons/icon-512.png", "/offline",
]


@bp.route("/manifest.webmanifest")
def manifest():
    data = {
        "name": "Control de Parqueaderos", "short_name": "Parqueaderos",
        "description": "Control y pago de parqueaderos residenciales",
        "lang": "es", "dir": "ltr", "start_url": "/?source=pwa", "scope": "/", "id": "/",
        "display": "standalone", "orientation": "any",
        "background_color": "#1f4e8c", "theme_color": "#1f4e8c",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [{"name": "Entradas y salidas", "url": "/accesos/"}, {"name": "Mis cobros", "url": "/portal/cobros"}],
    }
    resp = make_response(jsonify(data))
    resp.headers["Content-Type"] = "application/manifest+json"
    return resp


@bp.route("/sw.js")
def service_worker():
    resp = make_response(render_template("pwa/sw.js", version=SW_VERSION, precache=PRECACHE))
    resp.headers["Content-Type"] = "application/javascript"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.route("/offline")
def offline():
    return render_template("pwa/offline.html")
