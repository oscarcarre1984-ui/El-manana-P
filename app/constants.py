"""Catálogos, roles y matriz de permisos."""

ROLE_ADMIN = "admin_general"
ROLE_MANAGER = "admin_conjunto"
ROLE_GUARD = "vigilante"
ROLE_RESIDENT = "residente"
ROLE_ACCOUNTING = "contabilidad"
ROLE_SUPER = "superusuario"

ROLES = {
    ROLE_SUPER: "Súper usuario",
    ROLE_ADMIN: "Administrador general",
    ROLE_MANAGER: "Administrador del conjunto",
    ROLE_GUARD: "Vigilante",
    ROLE_RESIDENT: "Residente",
    ROLE_ACCOUNTING: "Contabilidad",
}

VEHICLE_TYPES = {
    "car": "Automóvil",
    "motorcycle": "Motocicleta",
    "bicycle": "Bicicleta",
    "other": "Otro",
}

SPACE_TYPES = {
    "car": "Automóvil",
    "accessible": "Movilidad reducida",
    "motorcycle": "Motocicleta",
    "bicycle": "Bicicleta",
    "other": "Otro",
}
# Tipos de espacio donde cabe cada tipo de vehículo
SPACE_FITS = {
    "car": {"car", "accessible", "other"},
    "motorcycle": {"motorcycle", "other"},
    "bicycle": {"bicycle", "other"},
    "other": {"other", "car"},
}

SPACE_CATEGORIES = {"private": "Privado", "communal": "Comunal", "visitor": "Visitantes"}
SPACE_STATUS = {
    "available": "Disponible",
    "occupied": "Ocupado",
    "reserved": "Reservado",
    "out_of_service": "Fuera de servicio",
}

REGISTRY_STATUS = {"active": "Activo", "inactive": "Inactivo"}
KINDS = {"resident": "Residente", "visitor": "Visitante"}

PAYMENT_METHODS = {"cash": "Efectivo", "transfer": "Transferencia", "electronic": "Medio electrónico"}
CHARGE_KINDS = {"usage": "Uso por tiempo", "monthly": "Mensualidad"}
CHARGE_STATUS = {"pending": "Pendiente", "paid": "Pagado", "overdue": "Vencido", "void": "Anulado"}

_A, _M, _G, _R, _C = ROLE_ADMIN, ROLE_MANAGER, ROLE_GUARD, ROLE_RESIDENT, ROLE_ACCOUNTING

PERMISSIONS = {
    "dashboard.view": {_A, _M, _C},
    "users.manage": {_A},
    "residents.view": {_A, _M},
    "residents.manage": {_A, _M},
    "spaces.view": {_A, _M, _G},
    "spaces.manage": {_A, _M},
    "access.operate": {_A, _M, _G},
    "tariffs.view": {_A, _M, _C},
    "tariffs.manage": {_A, _M},
    "payments.view": {_A, _M, _C},
    "payments.collect": {_A, _M, _G, _C},
    "payments.void": {_A, _C},
    "payments.reconcile": {_A, _C},
    "reports.view": {_A, _M, _C},
    "audit.view": {_A, _M},
    "portal.use": {_R},
    "system.admin": {_A},
    "monthly.generate": {_A, _M, _C},
    "super.manage": {ROLE_SUPER},
}
