# Control y pago de parqueaderos residenciales

Aplicación web (Flask + SQLAlchemy + SQLite/PostgreSQL) para controlar entradas y salidas, gestionar espacios,
liquidar tarifas automáticamente, registrar y conciliar pagos, y generar reportes y auditoría.
Incluye **respaldo automático en Firebase Cloud Firestore** y está lista para publicarse en **GitHub** y
desplegarse en **Google Cloud Run**.

## Contenido

1. [Instructivo rápido (5 pasos)](#1-instructivo-rápido-5-pasos)
2. [Instalación y uso local](#2-instalación-y-uso-local)
3. [Variables de entorno](#3-variables-de-entorno)
4. [Configurar Firebase (Firestore)](#4-configurar-firebase-firestore)
5. [Publicar en GitHub](#5-publicar-en-github)
6. [Desplegar en la web con Cloud Run](#6-desplegar-en-la-web-con-cloud-run)
7. [Uso como app de celular (PWA)](#7-uso-como-app-de-celular-pwa)
8. [Roles, súper usuario, mensualidades y comprobantes](#8-roles-súper-usuario-mensualidades-y-comprobantes)
9. [Reglas de negocio, arquitectura y seguridad](#9-reglas-de-negocio-arquitectura-y-seguridad)
10. [Copias de seguridad y limitaciones](#10-copias-de-seguridad-y-limitaciones)

---

## 1. Instructivo rápido (5 pasos)

Requisitos: **Python 3.12** y **git**. Para Firebase y la web además: una cuenta de Google, **Node.js** (solo para
desplegar las reglas), **gcloud CLI** y **Docker o Podman** (para Cloud Run).

```bash
# 1) Entorno virtual e instalación
python3.12 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2) Configuración (copie la plantilla; .env nunca se sube a GitHub)
cp .env.example .env

# 3) Datos de prueba (las contraseñas se generan al azar y se guardan en instance/demo_credentials.txt)
flask --app run seed --reset

# 4) Pruebas
python -m pytest -q

# 5) Ejecutar  →  http://127.0.0.1:5000
flask --app run run
```

Después: [configure Firebase](#4-configurar-firebase-firestore) → [publique en GitHub](#5-publicar-en-github) →
[despliegue en Cloud Run](#6-desplegar-en-la-web-con-cloud-run).

---

## 2. Instalación y uso local

### 2.1 Entorno virtual, dependencias y pruebas

```bash
python3.12 -m venv .venv                 # crear el entorno virtual
source .venv/bin/activate                # activarlo (Windows: .venv\Scripts\activate)
pip install -r requirements.txt          # instalar dependencias (versiones fijadas)
python -m pytest -q                      # ejecutar las pruebas (200 pruebas, ~1 minuto)
```

Sin activar el entorno también sirve: `.venv/bin/pip install -r requirements.txt` y `.venv/bin/python -m pytest -q`.

### 2.2 Ejecutar

```bash
cp .env.example .env                     # una sola vez
flask --app run seed --reset             # crea la BD con datos de prueba (30 días de operación)
flask --app run run                      # http://127.0.0.1:5000 (solo este equipo)
```

También: `python run.py` (usa `HOST` y `PORT` del entorno). Por seguridad la aplicación **no escucha en `0.0.0.0`**.

Las **credenciales de prueba se generan al azar** y quedan en `instance/demo_credentials.txt` (permisos 0600).
Usuarios: `admin`, `gerente`, `vigilante`, `vigilante2`, `contador`, `residente` y `superusuario`.

> **macOS:** el puerto 5000 puede estar ocupado por *AirPlay Receiver*. Use `PORT=5050 python run.py` o
> `flask --app run run --port 5050`.

### 2.3 Producción sin contenedor

No cree usuarios demo. Cree el primero con:

```bash
flask --app run create-superuser dueno          # pide la contraseña; crea además una licencia inicial de 12 meses
flask --app run create-admin administrador      # administrador general
gunicorn -c gunicorn.conf.py run:app            # usa HOST y PORT; póngalo detrás de un proxy con TLS 1.2+
```

Con `FORCE_HTTPS=1` las cookies se marcan `Secure` y se envía HSTS.

---

## 3. Variables de entorno

La plantilla completa y comentada es [`.env.example`](.env.example). En local se cargan desde `.env`; en producción
vienen del entorno del servicio (Secret Manager en Cloud Run).

| Variable | Uso |
|---|---|
| `HOST` | Interfaz de escucha. Por defecto `127.0.0.1`. `internal` = IP privada del contenedor (Cloud Run). `0.0.0.0` se rechaza. |
| `PORT` | Puerto. Por defecto `5000`. Cloud Run lo define solo (`8080`). |
| `SECRET_KEY` | Firma de sesiones y cadena de integridad de pagos. Si falta, en local se genera en `instance/secret_key` (0600). **No la cambie** una vez hay pagos. |
| `FIELD_ENCRYPTION_KEY` | Clave Fernet que cifra teléfono y correo de residentes. En local se genera en `instance/field_key`. **Respáldela aparte**: sin ella esos datos no se pueden leer. |
| `REQUIRE_ENV_SECRETS` | `1` = exige las dos claves anteriores en el entorno (no genera archivos). Obligatorio en contenedores. |
| `DATABASE_URL` | Vacío = SQLite en `instance/`. PostgreSQL: `postgresql+psycopg://USUARIO:CLAVE@HOST:5432/BD`. |
| `FORCE_HTTPS` | `1` = cookies `Secure` + HSTS. |
| `PROXY_FIX_HOPS` | Proxies de confianza delante de la app (Cloud Run = `1`) para obtener la IP y el esquema reales. |
| `SESSION_MINUTES` | Inactividad máxima de sesión (30). |
| `APP_TIMEZONE` | Zona horaria de negocio (`America/Bogota`). Las fechas se guardan en UTC. |
| `BACKUP_DIR`, `BACKUP_KEEP` | Destino y rotación de copias (solo SQLite). |
| `FIREBASE_SYNC_ENABLED` | `1` = copia automática a Firestore. Por defecto `0`. |
| `FIREBASE_PROJECT_ID` | ID del proyecto de Firebase. Obligatorio si la sincronización está activa. |
| `FIREBASE_CREDENTIALS_PATH` | Ruta al JSON de la cuenta de servicio (fuera del repositorio). **Vacío** = credenciales por defecto de Google (recomendado en Cloud Run). |
| `FIREBASE_COLLECTION_PREFIX` | Prefijo de las colecciones (`parqueaderos_`). Solo letras, números, `-` y `_`. |
| `FIREBASE_TIMEOUT_SECONDS` | Tiempo máximo por escritura (5). |
| `DEVICE_API_KEY_SHA256` | SHA-256 de la API key de cámaras/lectores. Sin valor, la API responde 503. |
| `PAYMENT_WEBHOOK_SECRET` | Secreto HMAC del webhook de la pasarela. Sin valor, responde 503. |
| `WEB_CONCURRENCY`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT` | Ajustes de gunicorn (1, 8, 60). |

Generar las claves:

```bash
python -c "import secrets; print(secrets.token_hex(32))"                                  # SECRET_KEY
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" # FIELD_ENCRYPTION_KEY
```

---

## 4. Configurar Firebase (Firestore)

### 4.1 Cómo funciona

* La base **SQLite/PostgreSQL sigue siendo la base operativa** (la aplicación depende de relaciones, índices únicos
  parciales y transacciones que Firestore no ofrece). **Firestore es un respaldo/espejo de solo escritura.**
* Cada registro **creado, actualizado o eliminado** se copia a Firestore automáticamente, **después** de que la
  transacción se confirma (si se revierte, no se envía nada). Una colección por tabla: `<prefijo><tabla>`
  (por ejemplo `parqueaderos_payments`), y el ID del documento es la clave primaria.
* La copia corre en un hilo en segundo plano con reintentos. **Una falla de Firebase nunca bloquea una operación**:
  queda en el registro del servidor y se corrige con `flask --app run firestore-sync`.
* También se replican las acciones del súper usuario (eliminar y «borrar todo» quitan los documentos de Firestore).
* **Seguridad de los datos**: se usa `firebase-admin` solo en el servidor. El navegador nunca recibe credenciales.
  `password_hash` **no se envía**; teléfono y correo viajan **cifrados** (la misma clave Fernet de la app). Nombres,
  placas y valores sí se almacenan en claro en Firestore: trátelo como un sistema con datos personales.

### 4.2 Pasos (una sola vez)

**1. Crear el proyecto y la base.** En <https://console.firebase.google.com> → *Agregar proyecto*. Luego
*Compilación → Firestore Database → Crear base de datos* → modo **producción**. La ubicación **no se puede cambiar**
después (por ejemplo `southamerica-east1` o `nam5`). Anote el **ID del proyecto** (*Configuración del proyecto → General*).

**2. Elegir cómo se autentica el servidor** (una de las dos):

* **A. Sin archivos de clave (recomendada, y la única en Cloud Run).** Deje `FIREBASE_CREDENTIALS_PATH` vacío.
  En su equipo: `gcloud auth application-default login`.
* **B. Archivo de cuenta de servicio.** *Configuración del proyecto → Cuentas de servicio → Generar nueva clave
  privada*. Guarde el JSON **fuera del repositorio** y restrinja el acceso:

  ```bash
  mkdir -p ~/secretos && mv ~/Descargas/*firebase-adminsdk*.json ~/secretos/firebase-sa.json
  chmod 600 ~/secretos/firebase-sa.json
  ```

  `.gitignore` y `.dockerignore` ya excluyen `*firebase-adminsdk*.json`, `serviceAccount*.json` y similares,
  pero **la ruta segura es siempre fuera de la carpeta del proyecto**.

**3. Editar `.env`:**

```ini
FIREBASE_SYNC_ENABLED=1
FIREBASE_PROJECT_ID=mi-parqueadero-12345
FIREBASE_CREDENTIALS_PATH=/Users/usuario/secretos/firebase-sa.json   # vacío si usa la opción A
FIREBASE_COLLECTION_PREFIX=parqueaderos_
```

**4. Probar la conexión y hacer la carga inicial:**

```bash
flask --app run firestore-check          # escribe, lee y borra un documento de prueba
flask --app run firestore-sync           # copia TODA la base operativa a Firestore (idempotente)
flask --app run firestore-sync --prune   # además elimina de Firestore lo que ya no existe en la base operativa
```

Desde ese momento todo cambio se copia solo. Use `firestore-sync` tras una caída prolongada de la red o de Firebase.

### 4.3 Reglas de seguridad de Firestore

[`firestore.rules`](firestore.rules) **bloquea todo acceso directo de clientes** (web, Android, iOS). El servidor
usa el SDK Admin, que se autentica por IAM e ignora las reglas:

```
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    match /{document=**} { allow read, write: if false; }
  }
}
```

Instalar la CLI de Firebase y desplegar las reglas ([`firebase.json`](firebase.json) ya apunta a los archivos):

```bash
npm install -g firebase-tools
firebase login
firebase deploy --only firestore:rules --project mi-parqueadero-12345
```

Para ver los datos use la consola de Firebase (acceso por IAM, no por reglas).

### 4.4 Firebase Hosting y Flask: qué usar

**Firebase Hosting no ejecuta una aplicación Flask**: sirve archivos estáticos y no corre Python. Flask necesita un
servidor de aplicaciones. La arquitectura recomendada es:

```
Navegador ──HTTPS──► Cloud Run (Flask + gunicorn) ──► PostgreSQL (Cloud SQL)   base operativa
                              └──firebase-admin──► Cloud Firestore            respaldo/sincronización
```

Hosting puede reenviar a Cloud Run (*rewrites*) para usar un dominio de Firebase, pero según la documentación de
Firebase en ese modo solo se reenvía la cookie `__session` y esta aplicación usa la cookie `session`, por lo que el
inicio de sesión fallaría. **Use directamente la URL de Cloud Run o un dominio asignado a Cloud Run.**

---

## 5. Publicar en GitHub

Antes de subir, confirme que `.gitignore` está presente y que **no hay secretos**:

```bash
git init -b main
git add .
git status                                   # revise la lista: no debe aparecer .env, instance/, backups/ ni *.json de claves
git ls-files | grep -Ei "\.env$|instance/|backups/|adminsdk|serviceaccount|\.db$|credentials" || echo "Limpio"
git commit -m "Aplicación de gestión de parqueaderos"
```

Crear el repositorio **privado** y subirlo, con la CLI de GitHub (`gh`):

```bash
gh auth login
gh repo create parqueaderos --private --source=. --remote=origin --push
```

O sin `gh`: cree un repositorio vacío en <https://github.com/new> y luego:

```bash
git remote add origin https://github.com/SU_USUARIO/parqueaderos.git
git push -u origin main
```

Cambios posteriores: `git add . && git commit -m "Descripción" && git push`.

**Si subió un secreto por error**: revóquelo de inmediato (Firebase: *Cuentas de servicio → administrar claves → eliminar*;
`SECRET_KEY`/`FIELD_ENCRYPTION_KEY` rotadas) y cree una nueva; borrar el commit **no** basta porque el historial queda público.

---

## 6. Desplegar en la web con Cloud Run

> **Importante:** el sistema de archivos de Cloud Run es **temporal**. En la web use **PostgreSQL (Cloud SQL)**; SQLite
> y los archivos locales se pierden cuando la instancia se reinicia. El **logo** se guarda en `BRANDING_DIR`: si no
> monta un volumen persistente, se pierde al reiniciar (vuelva a subirlo desde *Súper usuario → Apariencia*) o monte un
> bucket de Cloud Storage como volumen y apunte `BRANDING_DIR` a él.

Sustituya `PROYECTO`, `REGION` y las contraseñas por sus valores. Región de ejemplo: `southamerica-east1`.

### 6.1 Preparar Google Cloud

```bash
gcloud auth login
gcloud config set project PROYECTO
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
    sqladmin.googleapis.com firestore.googleapis.com
```

### 6.2 Base de datos PostgreSQL (Cloud SQL)

```bash
gcloud sql instances create parqueaderos-db --database-version=POSTGRES_16 --tier=db-f1-micro --region=REGION
gcloud sql databases create parqueaderos --instance=parqueaderos-db
gcloud sql users create appuser --instance=parqueaderos-db --password='CLAVE_LARGA_Y_ALEATORIA'
```

### 6.3 Secretos (Secret Manager)

```bash
python -c "import secrets; print(secrets.token_hex(32))" | gcloud secrets create parqueaderos-secret-key --data-file=-
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" | gcloud secrets create parqueaderos-field-key --data-file=-
printf '%s' 'postgresql+psycopg://appuser:CLAVE_LARGA_Y_ALEATORIA@/parqueaderos?host=/cloudsql/PROYECTO:REGION:parqueaderos-db' \
  | gcloud secrets create parqueaderos-database-url --data-file=-
printf '%s' 'CONTRASEÑA_INICIAL_DEL_SUPER_USUARIO' | gcloud secrets create parqueaderos-super-password --data-file=-
```

> Guarde `parqueaderos-field-key` también en un lugar seguro aparte: **sin ella no se pueden leer los teléfonos y
> correos cifrados**.

### 6.4 Cuenta de servicio del servicio y permisos

```bash
gcloud iam service-accounts create parqueaderos-run --display-name="Parqueaderos (Cloud Run)"
SA=parqueaderos-run@PROYECTO.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding PROYECTO --member=serviceAccount:$SA --role=roles/datastore.user          # escribir en Firestore
gcloud projects add-iam-policy-binding PROYECTO --member=serviceAccount:$SA --role=roles/cloudsql.client         # conectar a Cloud SQL
gcloud projects add-iam-policy-binding PROYECTO --member=serviceAccount:$SA --role=roles/secretmanager.secretAccessor
```

Con esto **no se necesita ningún archivo JSON de claves** en Cloud Run: deje `FIREBASE_CREDENTIALS_PATH` vacío.

### 6.5 Construir y publicar la imagen

La imagen base es de Red Hat (política de seguridad) y requiere **iniciar sesión** (cuenta gratuita en
<https://access.redhat.com>). Por eso se construye en su equipo (Cloud Build no tiene esas credenciales):

```bash
gcloud artifacts repositories create parqueaderos --repository-format=docker --location=REGION
gcloud auth configure-docker REGION-docker.pkg.dev

podman login registry.redhat.io            # o: docker login registry.redhat.io
podman build --platform=linux/amd64 -t REGION-docker.pkg.dev/PROYECTO/parqueaderos/app:1 .
podman push  REGION-docker.pkg.dev/PROYECTO/parqueaderos/app:1
```

(Con Docker use `docker` en lugar de `podman`.) `--platform=linux/amd64` es imprescindible si su equipo es un Mac con
chip Apple (arm64): Cloud Run ejecuta imágenes amd64.

### 6.6 Desplegar el servicio

```bash
gcloud run deploy parqueaderos \
  --image=REGION-docker.pkg.dev/PROYECTO/parqueaderos/app:1 \
  --region=REGION \
  --service-account=$SA \
  --add-cloudsql-instances=PROYECTO:REGION:parqueaderos-db \
  --set-secrets=SECRET_KEY=parqueaderos-secret-key:latest,FIELD_ENCRYPTION_KEY=parqueaderos-field-key:latest,DATABASE_URL=parqueaderos-database-url:latest \
  --set-env-vars=FIREBASE_SYNC_ENABLED=1,FIREBASE_PROJECT_ID=PROYECTO,FIREBASE_COLLECTION_PREFIX=parqueaderos_ \
  --no-cpu-throttling \
  --allow-unauthenticated
```

* `--no-cpu-throttling` mantiene la CPU asignada entre peticiones para que la copia a Firestore (en segundo plano)
  termine; sin él una escritura puede demorarse hasta la siguiente petición (se corrige con `firestore-sync`).
* `--allow-unauthenticated` hace pública la dirección web; el acceso lo protege el inicio de sesión de la aplicación.
* El `Dockerfile` ya define `HOST=internal` (IP privada, nunca `0.0.0.0`), `FORCE_HTTPS=1`, `PROXY_FIX_HOPS=1` y
  `REQUIRE_ENV_SECRETS=1`; Cloud Run aporta `PORT`.

### 6.7 Crear el súper usuario y verificar

Ejecute el comando una sola vez como *job* con la misma imagen:

```bash
gcloud run jobs create parqueaderos-init \
  --image=REGION-docker.pkg.dev/PROYECTO/parqueaderos/app:1 --region=REGION --service-account=$SA \
  --set-cloudsql-instances=PROYECTO:REGION:parqueaderos-db \
  --set-secrets=SECRET_KEY=parqueaderos-secret-key:latest,FIELD_ENCRYPTION_KEY=parqueaderos-field-key:latest,DATABASE_URL=parqueaderos-database-url:latest,SUPERUSER_PASSWORD=parqueaderos-super-password:latest \
  --command=flask --args=--app,run,create-superuser,dueno
gcloud run jobs execute parqueaderos-init --region=REGION --wait

gcloud run services describe parqueaderos --region=REGION --format='value(status.url)'   # URL pública
```

Abra la URL, ingrese como `dueno` y cambie la contraseña. Para actualizar: construya otra etiqueta (`:2`),
súbala y ejecute `gcloud run deploy parqueaderos --image=...:2 --region=REGION`.

**Cuando cambie archivos estáticos** (`app/static`) suba `SW_VERSION` en `app/views/pwa.py` para renovar la caché de los celulares.

---

## 7. Uso como app de celular (PWA)

La aplicación es instalable: manifiesto (`/manifest.webmanifest`), service worker (`/sw.js`), íconos y pantalla
sin conexión. Solo se cachean archivos estáticos; **nunca** páginas, JSON ni PDF (datos personales y financieros).

* **Requisito: HTTPS.** Cloud Run ya lo entrega. En local solo funciona en `localhost`.
* **Android (Chrome):** menú ⋮ → *Instalar app* (o el botón "Instalar app" de la barra superior).
* **iPhone (Safari):** botón Compartir → *Añadir a pantalla de inicio*.
* **Probar sin certificado:** en Android con depuración USB, `chrome://inspect` → *Port forwarding* `5000 → localhost:5000`.

---

## 8. Roles, súper usuario, mensualidades y comprobantes

| Rol | Alcance |
|---|---|
| Administrador general | Todo, incluidos usuarios y copias de seguridad. |
| Administrador del conjunto | Parqueaderos, residentes, vehículos, tarifas, reportes, auditoría, accesos. |
| Vigilante | Consola de entradas/salidas, tablero, cobro en caja. |
| Contabilidad | Dashboard, cobros, pagos, anulaciones, conciliación, reportes financieros. |
| Residente | Portal: sus vehículos, movimientos, cobros, pagos y comprobantes (solo los propios). |
| **Súper usuario** | Todo lo anterior (salvo el portal de residentes) **más** licencias, apariencia y corrección de transacciones. Es el único rol que puede ver o crear otros súper usuarios. |

La matriz está en `app/constants.py` (`PERMISSIONS`) y se verifica en `tests/test_flows.py::test_role_matrix`.

### Súper usuario (menú «Súper usuario»)

* **Licencias** (`/super/licencias`): periodos de uso autorizados (inicio, vencimiento, activa/suspendida, extender 1–24
  meses). Sin licencia vigente la aplicación **se bloquea para todos** (pantalla de «servicio no disponible»; la API
  responde 402) excepto el súper usuario, que siempre puede ingresar a renovarla. Hay **días de gracia** configurables
  (3 por defecto) y un aviso desde 15 días antes. En bases existentes la migración crea una licencia de cortesía de 30 días.
  Una base nueva necesita una licencia: `create-superuser` crea una de 12 meses.
* **Apariencia y nombres** (`/super/apariencia`): nombre de la aplicación y del conjunto, **logo** (PNG/JPG/WEBP ≤ 2 MB;
  se re-codifica a PNG), color institucional (se valida el contraste), NIT, dirección, ciudad, teléfono, pie del
  comprobante, formato de impresión y días de gracia.
* **Transacciones** (`/super/transacciones`): modificar pagos, cobros y movimientos; eliminar uno a uno; o **borrar todas**.
  Cada acción exige **reconfirmar su contraseña** y un **motivo (≥ 10 caracteres)**; los borrados hacen antes una **copia
  de seguridad automática** (SQLite), recalculan la cadena de integridad de pagos y dejan en la auditoría los valores
  *anteriores*. «Borrar todo» exige escribir `BORRAR TODAS LAS TRANSACCIONES` y conserva residentes, vehículos,
  parqueaderos, tarifas, usuarios, licencias, configuración y la bitácora. **Es irreversible salvo restaurando una copia.**

### Mensualidades de parqueaderos privados

* Cree una tarifa de tipo **Mensualidad** (valor mensual y día de vencimiento; por defecto el 10).
* En **Mensualidades** se genera el cobro del mes para cada parqueadero privado con vehículo asignado. Es **idempotente**
  (índice único parqueadero + periodo + residente).
* Si el residente usa **su propio** parqueadero privado, el tiempo no genera cobro. Visitantes y otros parqueaderos
  siguen cobrándose por tiempo.
* Con mensualidades vencidas, el vigilante ve una **alerta** al registrar el ingreso (no se le impide entrar).

### Comprobante de pago imprimible

* Tras cobrar: **Imprimir** (`/pagos/comprobante/<id>/imprimir`), **Descargar PDF** y **Continuar**. Incluye logo,
  nombre, NIT, dirección, ciudad, teléfono, datos del pago, pie personalizado y huella de integridad.
* Formatos: **tiquete 80 mm** (impresora térmica) u **hoja carta**; el PDF respeta el mismo formato.
* Opción de **abrir la impresión automáticamente** al cobrar. Los residentes imprimen solo sus propios comprobantes.
* Con la CSP estricta no hay scripts en línea: el botón usa `data-print` y el autoprint `data-autoprint` (`app.js`).

---

## 9. Reglas de negocio, arquitectura y seguridad

### Reglas de negocio clave

* **Una sola sesión abierta por placa y por parqueadero**, garantizado también con índices únicos parciales en la BD.
* **Liquidación** (`app/services/tariffs.py`): gracia → días completos (tarifa día) → resto por hora + fracción
  (la fracción nunca supera la hora) con tarifa nocturna por minuto → tope por día para el resto → tope máximo.
  Se elige la tarifa activa vigente de mayor prioridad y especificidad (eventos/temporadas con fechas).
* El cobro guarda el **desglose del cálculo**; modificar una tarifa no cambia cobros ya generados. Cada cambio de
  tarifa queda en `tariff_history` (antes → después, usuario, fecha) y en la auditoría.
* **Pagos**: parciales permitidos, sin sobrepago, referencia obligatoria en transferencia/electrónico. No se borran:
  se **anulan** con motivo (solo el súper usuario puede eliminarlos). Cada pago se encadena con HMAC-SHA256 al anterior;
  `flask --app run verify-integrity` (y la pantalla de conciliación) detectan cualquier alteración directa en la BD.
* Estados de cobro: pendiente, pagado, vencido (visitantes vencen el mismo día, residentes a 5 días), anulado.
* **Auditoría** de solo inserción (el ORM bloquea UPDATE/DELETE) con usuario, fecha/hora e IP.

### Arquitectura y extensibilidad

```
app/models.py                   modelo relacional
app/services/                   reglas de negocio (accesos, tarifas, pagos, reportes, auditoría, backup, firestore_sync…)
app/views/                      blueprints HTTP delgados; app/views/api.py = API de integración
app/templates, static           UI responsive sin scripts/estilos en línea (CSP estricta)
config.py                       configuración desde el entorno (.env solo en local)
gunicorn.conf.py, Dockerfile    arranque con HOST/PORT y contenedor para Cloud Run
firestore.rules, firebase.json  reglas de Firestore (bloquean a los clientes)
```

* **Lectura de placas (LPR) y QR**: `POST /api/v1/access/events` con `X-API-Key` y
  `{"plate":"ABC123","direction":"in|out","source":"lpr|qr","vehicle_type":"car"}`. Reutiliza los mismos servicios que la
  consola del vigilante. Genere la clave con
  `python -c "import secrets,hashlib;k=secrets.token_urlsafe(32);print(k,hashlib.sha256(k.encode()).hexdigest())"`.
* **Pasarela de pagos**: implemente `PaymentGateway` (`app/services/payments.py`), regístrela con `set_gateway()` y apunte el
  webhook a `POST /api/v1/payments/webhook` (firma HMAC `X-Signature`, idempotente).
* **Escalamiento**: PostgreSQL (índices parciales, `RETURNING` y bloqueos de fila ya probados). La app no guarda estado
  en memoria entre peticiones, por lo que puede correr varias instancias.

### Protección de datos y seguridad

Contraseñas con hash scrypt y política mínima de 10 caracteres; bloqueo tras 5 intentos fallidos; cambio obligatorio en
el primer ingreso; CSRF en todos los formularios; cookies HttpOnly/SameSite; CSP, X-Frame-Options, nosniff; teléfono y
correo cifrados en reposo (Fernet); consultas parametrizadas; Excel protegido contra inyección de fórmulas; errores
genéricos al usuario y detalle solo en el registro del servidor; sin credenciales en el código ni en el navegador;
dependencias fijadas y revisadas con `pip-audit` (sin vulnerabilidades conocidas al momento de publicar).

Revise periódicamente: `pip install pip-audit && pip-audit -r requirements.txt`.

---

## 10. Copias de seguridad y limitaciones

### Copias de seguridad

* **Firestore** es una copia continua de los datos (ver sección 4); **no sustituye** una copia de la base operativa:
  no contiene `password_hash` ni el contador interno de consecutivos, y los cambios hechos con SQL fuera de la app no se replican.
* SQLite: menú *Copias de seguridad* (admin general) o `flask --app run backup`. Programada (cron diario):
  `0 2 * * * cd /ruta/parqueaderos && .venv/bin/flask --app run backup`.
* PostgreSQL / Cloud SQL: active las copias automáticas
  (`gcloud sql instances patch parqueaderos-db --backup-start-time=03:00`) o use `pg_dump`. Respalde también `FIELD_ENCRYPTION_KEY`.
* Las copias contienen datos personales (cifrados) y quedan con permisos 0600 en un directorio 0700; guárdelas fuera del servidor.

### Limitaciones conocidas

* La sincronización con Firestore es **de un solo sentido** (aplicación → Firestore). Editar datos directamente en
  Firestore **no** modifica la aplicación; use `firestore-sync` para volver a igualar Firestore con la base operativa.
* Cloud Run no tiene disco persistente: el logo y las copias en archivo requieren un volumen (ver sección 6).
* No se pudo construir la imagen ni ejecutar el emulador de Firestore en el equipo de desarrollo (sin Docker ni Node);
  la sincronización se probó con un Firestore simulado y PostgreSQL real. Haga `firestore-check` contra su proyecto antes de producción.
* Sin MFA ni SSO (SAML/OIDC): autenticación local usuario/contraseña. Para una política corporativa que lo exija, integre OIDC.
* No hay límite de peticiones por IP (solo bloqueo por cuenta); aplíquelo en el balanceador o en Cloud Armor.
* Chart.js 4.5.1 se sirve localmente (`static/js/chart.umd.min.js`, licencia MIT) para no depender de CDN.
