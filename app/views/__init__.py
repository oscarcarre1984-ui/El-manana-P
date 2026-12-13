def register_blueprints(app):
    from . import (access, admin, api, auth, branding, main, monthly, payments, portal, pwa, reports, residents, spaces,
                   superuser, tariffs)
    for mod in (auth, main, residents, spaces, access, tariffs, payments, portal, reports, admin, pwa, branding, superuser, monthly):
        app.register_blueprint(mod.bp)
    app.register_blueprint(api.bp)
    from ..extensions import csrf
    csrf.exempt(api.bp)  # autenticada por API key / firma HMAC, no por cookie
