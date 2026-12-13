# Imagen para Google Cloud Run (también sirve para cualquier host con contenedores).
#
# Base: imagen mínima oficial de Red Hat (registry.redhat.io exige iniciar sesión gratuita:
#   podman login registry.redhat.io   |   docker login registry.redhat.io
# Construcción local y publicación en Artifact Registry: ver README, sección "Desplegar en Cloud Run".
FROM registry.redhat.io/ubi9/python-312-minimal:latest

# Sin .pyc ni buffer de salida (los registros llegan de inmediato a Cloud Logging)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    REQUIRE_ENV_SECRETS=1 \
    HOST=internal \
    PORT=8080 \
    FORCE_HTTPS=1 \
    PROXY_FIX_HOPS=1

WORKDIR /opt/app-root/src

# Dependencias primero (aprovecha la caché de capas)
COPY --chown=1001:0 requirements.txt .
RUN pip install -r requirements.txt

# Código de la aplicación (.dockerignore excluye .env, credenciales, bases de datos y pruebas)
COPY --chown=1001:0 . .

# Nunca como root
USER 1001

EXPOSE 8080

# HOST=internal enlaza con la IP privada del contenedor (nunca 0.0.0.0); el puerto lo define PORT
CMD ["gunicorn", "-c", "gunicorn.conf.py", "run:app"]
