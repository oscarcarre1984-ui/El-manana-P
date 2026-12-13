"""Datos de prueba. Las contraseñas se generan al azar y se guardan en instance/demo_credentials.txt (0600)."""
import random
import secrets
from datetime import date, datetime, time, timedelta

from sqlalchemy import select

from . import constants as C
from .extensions import db
from .models import License, Resident, Tariff, TariffHistory, User, Vehicle, ParkingSpace
from .services import access, audit, monthly, payments
from .utils import local_today, to_utc, utcnow
from config import INSTANCE_DIR

NAMES = ["Carlos Andrés Pérez", "María Fernanda Gómez", "Juan David Rodríguez", "Luisa Marina Torres",
         "Andrés Felipe Castro", "Diana Carolina Rojas", "Jorge Iván Ramírez", "Paola Andrea Vargas",
         "Camilo Esteban Ruiz", "Natalia Sofía Herrera", "Sergio Alejandro Mejía", "Laura Valentina Cruz",
         "Héctor Fabio Moreno", "Claudia Patricia Ortiz", "Ricardo Alfonso Silva", "Mónica Lucía Duarte"]
BRANDS = [("Mazda", "Gris"), ("Renault", "Rojo"), ("Chevrolet", "Blanco"), ("Kia", "Negro"), ("Toyota", "Azul"),
          ("Nissan", "Plata"), ("Hyundai", "Blanco"), ("Ford", "Gris")]


def _plate_car(rng):
    return "".join(rng.choices("ABCDEFGHJKLMNPRSTUVWXYZ", k=3)) + f"{rng.randint(100, 999)}"


def _plate_moto(rng):
    return "".join(rng.choices("ABCDEFGHJKLMNPRSTUVWXYZ", k=3)) + f"{rng.randint(10, 99)}" + rng.choice("ABCDEFGH")


def _tariffs(today):
    mk = lambda **kw: Tariff(**{"active": True, "grace_minutes": 0, "priority": 0, **kw})  # noqa: E731
    return [
        mk(name="Visitante – Automóvil", kind="visitor", vehicle_type="car", hourly_rate=3000, fraction_minutes=15,
           fraction_rate=900, daily_rate=20000, night_start=time(22, 0), night_end=time(6, 0), night_hourly_rate=2000,
           grace_minutes=10, max_charge=60000),
        mk(name="Visitante – Motocicleta", kind="visitor", vehicle_type="motorcycle", hourly_rate=1500,
           fraction_minutes=15, fraction_rate=450, daily_rate=8000, grace_minutes=10, max_charge=24000),
        mk(name="Visitante – Bicicleta", kind="visitor", vehicle_type="bicycle", hourly_rate=0),
        mk(name="Visitante – General (otros)", kind="visitor", hourly_rate=3500, daily_rate=24000, grace_minutes=10),
        mk(name="Residente – Uso adicional", kind="resident", hourly_rate=1500, daily_rate=9000,
           grace_minutes=720, max_charge=30000),
        mk(name="Residente – Motocicleta", kind="resident", vehicle_type="motorcycle", hourly_rate=600,
           daily_rate=3500, grace_minutes=720),
        mk(name="Evento – Bazar comunal", kind="visitor", hourly_rate=2000, daily_rate=8000, grace_minutes=15,
           max_charge=8000, valid_from=today + timedelta(days=7), valid_to=today + timedelta(days=8), priority=10),
        mk(name="Mensualidad – Parqueadero privado", kind="monthly", monthly_rate=120000, due_day=10),
    ]


def seed_demo(reset: bool = False):
    if reset:
        db.drop_all()
    db.create_all()
    if db.session.scalar(select(User.id).limit(1)):
        raise SystemExit("La base ya tiene datos. Use --reset para recargar.")
    rng = random.Random(2026)
    today = local_today()

    # Tarifas con historial inicial
    for t in _tariffs(today):
        db.session.add(t)
        db.session.flush()
        db.session.add(TariffHistory(tariff_id=t.id, version=1, change_type="create", changed_by="sistema",
                                     changes="{}", snapshot=__import__("json").dumps(t.snapshot(), default=str)))

    # Parqueaderos
    spaces = []
    for i in range(1, 17):
        spaces.append(ParkingSpace(code=f"P-{i:02d}", location="Sótano 1", space_type="car", category="private"))
    for i in range(17, 21):
        spaces.append(ParkingSpace(code=f"P-{i:02d}", location="Sótano 2", space_type="car", category="private"))
    spaces += [ParkingSpace(code="PM-01", location="Sótano 2", space_type="accessible", category="communal"),
               ParkingSpace(code="C-01", location="Sótano 2", space_type="car", category="communal"),
               ParkingSpace(code="C-02", location="Sótano 2", space_type="car", category="communal"),
               ParkingSpace(code="C-03", location="Sótano 2", space_type="car", category="communal",
                            status="out_of_service", notes="Reparación de piso")]
    spaces += [ParkingSpace(code=f"V-{i:02d}", location="Zona visitantes", space_type="car", category="visitor")
               for i in range(1, 9)]
    spaces.append(ParkingSpace(code="V-09", location="Zona visitantes", space_type="accessible", category="visitor"))
    spaces += [ParkingSpace(code=f"M-{i:02d}", location="Zona motos", space_type="motorcycle", category="communal")
               for i in range(1, 7)]
    spaces += [ParkingSpace(code=f"VM-{i:02d}", location="Zona motos", space_type="motorcycle", category="visitor")
               for i in range(1, 4)]
    spaces.append(ParkingSpace(code="B-01", location="Bicicletero", space_type="bicycle", category="communal"))
    spaces.append(ParkingSpace(code="B-02", location="Bicicletero", space_type="bicycle", category="visitor"))
    spaces.append(ParkingSpace(code="C-04", location="Sótano 2", space_type="car", category="communal",
                               status="reserved", notes="Reservado para ambulancia/emergencias"))
    db.session.add_all(spaces)
    db.session.flush()
    private = [s for s in spaces if s.category == "private"]

    # Residentes y vehículos
    residents, vehicles = [], []
    for i, name in enumerate(NAMES):
        r = Resident(full_name=name, tower="ABC"[i % 3], unit=f"{(i // 3 + 1) * 100 + rng.randint(1, 8)}",
                     phone=f"3{rng.randint(10, 24)}{rng.randint(1000000, 9999999)}",
                     email=f"residente{i + 1}@ejemplo.com")
        residents.append(r)
        db.session.add(r)
    db.session.flush()
    for i, r in enumerate(residents):
        brand, color = BRANDS[i % len(BRANDS)]
        v = Vehicle(resident_id=r.id, plate=_plate_car(rng), vehicle_type="car", brand=brand, color=color,
                    space_id=private[i].id if i < len(private) else None)
        db.session.add(v)
        vehicles.append(v)
        if i % 3 == 0:
            m = Vehicle(resident_id=r.id, plate=_plate_moto(rng), vehicle_type="motorcycle", brand="Yamaha",
                        color="Negro")
            db.session.add(m)
            vehicles.append(m)
        if i % 5 == 0:
            db.session.add(Vehicle(resident_id=r.id, plate=f"BIC{i:03d}", vehicle_type="bicycle", brand="GW",
                                   color="Verde"))
    residents[-1].status = "inactive"
    db.session.flush()

    # Usuarios (contraseñas aleatorias)
    creds = []
    spec = [("admin", "Administrador General", C.ROLE_ADMIN, None), ("gerente", "Administrador del Conjunto", C.ROLE_MANAGER, None),
            ("vigilante", "Vigilante Turno Día", C.ROLE_GUARD, None), ("vigilante2", "Vigilante Turno Noche", C.ROLE_GUARD, None),
            ("contador", "Contabilidad", C.ROLE_ACCOUNTING, None), ("residente", residents[0].full_name, C.ROLE_RESIDENT, residents[0].id),
            ("superusuario", "Súper Usuario", C.ROLE_SUPER, None)]
    for username, full, role, rid in spec:
        pw = secrets.token_urlsafe(9) + "aA1"
        u = User(username=username, full_name=full, role=role, resident_id=rid, email=f"{username}@ejemplo.com")
        u.set_password(pw)
        db.session.add(u)
        creds.append((username, C.ROLES[role], pw))
    db.session.add(License(name="Licencia anual (demostración)", starts_on=today, ends_on=today + timedelta(days=365),
                           created_by="sistema", notes="Licencia inicial generada por los datos de prueba."))
    db.session.commit()

    _history(rng, residents, vehicles)
    _monthly_history(rng)

    path = INSTANCE_DIR / "demo_credentials.txt"
    path.write_text("\n".join(f"{u:<12} {r:<28} {p}" for u, r, p in creds) + "\n")
    path.chmod(0o600)
    print("Credenciales de prueba guardadas en:", path)
    for u, r, p in creds:
        print(f"  {u:<12} {r:<28} {p}")


def _monthly_history(rng):
    """Mensualidades de los últimos 3 meses: unas pagadas, otras vencidas y otras al día."""
    today = local_today()
    now = utcnow()
    y, m = today.year, today.month
    periods = []
    for back in (2, 1, 0):
        mm = m - back
        yy = y
        while mm < 1:
            mm += 12
            yy -= 1
        periods.append(f"{yy}-{mm:02d}")
    for period, pay_ratio in zip(periods, (0.9, 0.65, 0.3)):  # los meses viejos están mejor pagados
        monthly.generate(period)
        for row in monthly.plan(period):
            c = row["charge"]
            if not c or rng.random() > pay_ratio:
                continue
            when = to_utc(datetime.combine(c.due_date - timedelta(days=rng.randint(0, 8)), time(10, 0)))
            when = min(when, now - timedelta(minutes=1))
            method = rng.choices(list(C.PAYMENT_METHODS), [30, 45, 25])[0]
            payments.register_payment(c.id, amount=None, method=method, user="contador", now=when,
                                      reference=f"TRX{rng.randint(100000, 999999)}" if method != "cash" else None)
    db.session.commit()


def _history(rng, residents, vehicles):
    """Simula 30 días de operación usando los mismos servicios que la aplicación."""
    today = local_today()
    active_vehicles = [v for v in vehicles if v.resident.status == "active" and v.is_active]
    for offset in range(30, 0, -1):
        day = today - timedelta(days=offset)
        events = []
        for _ in range(rng.randint(5, 9)):  # visitantes
            vt = rng.choices(["car", "motorcycle", "bicycle"], [75, 20, 5])[0]
            events.append(("visitor", vt, None, rng.randint(7 * 60, 22 * 60), rng.choice([8, 25, 45, 70, 120, 180, 300, 600, 1500])))
        for _ in range(rng.randint(3, 6)):  # residentes
            v = rng.choice(active_vehicles)
            events.append(("resident", v.vehicle_type, v, rng.randint(6 * 60, 20 * 60),
                           rng.choice([30, 120, 400, 600, 800, 1500]) if rng.random() < .35 else rng.randint(10, 300)))
        events.sort(key=lambda e: e[3])
        busy_until = {}
        for kind, vt, v, minute, dur in events:
            plate = v.plate if v else ((_plate_car(rng) if vt == "car" else _plate_moto(rng)) if vt != "bicycle" else f"BIK{rng.randint(100, 999)}")
            start = to_utc(datetime.combine(day, time(0, 0)) + timedelta(minutes=minute))
            if plate in busy_until and busy_until[plate] >= start:
                continue
            end = start + timedelta(minutes=dur)
            busy_until[plate] = end
            try:
                sess = access.register_entry(plate, user=rng.choice(["vigilante", "vigilante2"]), kind=kind,
                                             vehicle_type=vt, visitor_name=None, now=start)
                _, charge, _ = access.register_exit(sess, user="vigilante", now=end)
            except Exception:
                db.session.rollback()
                continue
            if not charge:
                continue
            pay_it = rng.random() < (0.97 if kind == "visitor" else 0.6)
            if pay_it:
                method = rng.choices(list(C.PAYMENT_METHODS), [55, 25, 20])[0]
                ref = f"TRX{rng.randint(100000, 999999)}" if method != "cash" else None
                when = end + timedelta(minutes=rng.randint(1, 5)) if kind == "visitor" else end + timedelta(days=rng.randint(0, 4))
                when = min(when, utcnow() - timedelta(minutes=1))
                p = payments.register_payment(charge.id, amount=None, method=method, user=rng.choice(["contador", "vigilante"]),
                                              reference=ref, now=when)
                if offset > 6 and method != "cash":
                    p.reconciled, p.reconciled_at, p.reconciled_by = True, when + timedelta(days=2), "contador"
        db.session.commit()

    # Hoy: algunos vehículos dentro del conjunto
    now = utcnow()
    for plate_src, kind, vt in [(active_vehicles[0], "resident", None), (active_vehicles[2], "resident", None),
                                (active_vehicles[4], "resident", None)]:
        try:
            access.register_entry(plate_src.plate, user="vigilante", now=now - timedelta(minutes=rng.randint(20, 400)))
        except Exception:
            db.session.rollback()
    for i, vt in enumerate(["car", "car", "motorcycle"]):
        try:
            access.register_entry(_plate_car(rng) if vt == "car" else _plate_moto(rng), user="vigilante", kind="visitor",
                                  vehicle_type=vt, now=now - timedelta(minutes=rng.randint(10, 200)), visitor_name=f"Visitante {i + 1}",
                                  host_resident_id=residents[i].id)
        except Exception:
            db.session.rollback()
    audit.log("system.seed", username="sistema")
    db.session.commit()
