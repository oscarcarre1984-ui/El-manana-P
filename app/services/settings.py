"""Configuración editable por el súper usuario: nombres, colores, logo y textos del recibo."""
import colorsys
import re
from io import BytesIO
from pathlib import Path

from flask import current_app, g, has_app_context
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from ..extensions import db
from ..models import Setting
from ..utils import BusinessError, utcnow

DEFAULTS = {
    "app_name": "Control de Parqueaderos",
    "org_name": "Conjunto Residencial",
    "org_nit": "",
    "org_address": "",
    "org_city": "",
    "org_phone": "",
    "brand_color": "#1f4e8c",
    "receipt_footer": "Gracias por su pago.",
    "receipt_format": "ticket",   # ticket (80 mm) | carta
    "receipt_autoprint": "0",     # 1 = abrir el diálogo de impresión tras cobrar
    "license_grace_days": "3",
    "logo_version": "",
}
LIMITS = {"app_name": 60, "org_name": 100, "org_nit": 30, "org_address": 120, "org_city": 60, "org_phone": 30,
          "receipt_footer": 160}
MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_LOGO_PIXELS = 25_000_000
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _logo_file() -> Path:
    return Path(current_app.config["BRANDING_DIR"]) / "logo.png"


def all_settings() -> dict:
    if has_app_context() and "settings_cache" in g:
        return g.settings_cache
    values = dict(DEFAULTS)
    values.update({s.key: s.value for s in db.session.scalars(select(Setting))})
    if has_app_context():
        g.settings_cache = values
    return values


def get(key: str) -> str:
    return all_settings().get(key, DEFAULTS.get(key, ""))


def save(values: dict):
    for key, value in values.items():
        if key not in DEFAULTS:
            raise KeyError(key)
        row = db.session.get(Setting, key)
        if row:
            row.value = value
        else:
            db.session.add(Setting(key=key, value=value))
    g.pop("settings_cache", None)


# --------------------------------------------------------------------------- colores
def _luminance(hex_color: str) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g_, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g_) + 0.0722 * ch(b)


def contrast_with_white(hex_color: str) -> float:
    return 1.05 / (_luminance(hex_color) + 0.05)


def validate_color(value: str) -> str:
    if not HEX_RE.match(value or ""):
        raise BusinessError("El color debe tener formato #RRGGBB.")
    if contrast_with_white(value) < 4.5:
        raise BusinessError("El color es demasiado claro: el texto blanco no se leería. Elija uno más oscuro.")
    return value.lower()


def _shade(hex_color: str, lightness_factor: float) -> str:
    r, g_, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g_, b)
    r, g_, b = colorsys.hls_to_rgb(h, max(0, min(1, l * lightness_factor)), s)
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g_ * 255), round(b * 255))


def _tint(hex_color: str, amount: float = 0.9) -> str:
    rgb = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    return "#{:02x}{:02x}{:02x}".format(*[round(c + (255 - c) * amount) for c in rgb])


def theme_css() -> str:
    c = get("brand_color")
    if not HEX_RE.match(c):
        c = DEFAULTS["brand_color"]
    return f":root{{--blue:{c};--blue-d:{_shade(c, 0.72)};--blue-l:{_tint(c)}}}\n"


# --------------------------------------------------------------------------- logo
def has_logo() -> bool:
    return _logo_file().exists()


def save_logo(data: bytes):
    """Valida y reprocesa el logo: se re-codifica a PNG para descartar cualquier contenido ajeno a la imagen."""
    if not data:
        raise BusinessError("El archivo del logo está vacío.")
    if len(data) > MAX_LOGO_BYTES:
        raise BusinessError("El logo no puede superar 2 MB.")
    try:
        probe = Image.open(BytesIO(data))
        probe.verify()
        img = Image.open(BytesIO(data))
        if img.format not in ("PNG", "JPEG", "WEBP"):
            raise BusinessError("Formato no permitido. Use PNG, JPG o WEBP.")
        if img.size[0] * img.size[1] > MAX_LOGO_PIXELS:
            raise BusinessError("La imagen es demasiado grande (máx. 25 megapíxeles).")
        img = img.convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
        raise BusinessError("El archivo no es una imagen válida.")
    img.thumbnail((400, 400))
    target = _logo_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    buf = BytesIO()
    img.save(buf, "PNG", optimize=True)
    target.write_bytes(buf.getvalue())
    target.chmod(0o640)
    save({"logo_version": str(int(utcnow().timestamp()))})


def remove_logo():
    _logo_file().unlink(missing_ok=True)
    save({"logo_version": ""})


def logo_path() -> Path | None:
    f = _logo_file()
    return f if f.exists() else None
