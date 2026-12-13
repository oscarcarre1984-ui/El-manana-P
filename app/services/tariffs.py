"""Motor de liquidación de tarifas.

Reglas:
1. Se selecciona la tarifa activa que aplique (tipo de usuario, tipo de vehículo, vigencia) con mayor
   prioridad y mayor especificidad.
2. Si el tiempo total <= tiempo de gracia, el valor es 0.
3. Cada bloque completo de 24 h se cobra a la tarifa por día (o 24 h x tarifa por hora si no hay tarifa por día).
4. El resto se cobra por hora completa + fracción (si hay tarifa por fracción; la fracción nunca supera
   el valor de la hora). Los minutos en horario nocturno usan la tarifa nocturna si está definida.
5. El resto no puede superar la tarifa por día; el total no puede superar el tope máximo.
"""
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import select

from ..extensions import db
from ..models import Tariff
from ..utils import BusinessError, to_local


@dataclass
class Liquidation:
    amount: int
    minutes: int
    tariff: Tariff | None
    detail: dict = field(default_factory=dict)

    def as_json(self) -> str:
        return json.dumps(self.detail, ensure_ascii=False)


def select_tariff(kind: str, vehicle_type: str, on_date: date) -> Tariff | None:
    candidates = db.session.scalars(select(Tariff).where(Tariff.active.is_(True))).all()
    best, best_key = None, None
    for t in candidates:
        if t.kind == "monthly" or t.kind not in (kind, "all"):
            continue
        if t.vehicle_type and t.vehicle_type != vehicle_type:
            continue
        if t.valid_from and on_date < t.valid_from:
            continue
        if t.valid_to and on_date > t.valid_to:
            continue
        key = (t.priority, 1 if t.vehicle_type else 0, 1 if t.kind != "all" else 0, t.id)
        if best_key is None or key > best_key:
            best, best_key = t, key
    return best


def _bill(minutes: int, hourly: int, frac_minutes: int | None, frac_rate: int | None) -> int:
    if minutes <= 0 or hourly <= 0:
        return 0
    if frac_minutes and frac_rate:
        hours, rem = divmod(minutes, 60)
        cost = hours * hourly
        if rem:
            cost += min(math.ceil(rem / frac_minutes) * frac_rate, hourly)
        return cost
    return math.ceil(minutes / 60) * hourly


def _is_night(t: time, start: time, end: time) -> bool:
    if start <= end:
        return start <= t < end
    return t >= start or t < end


def liquidate(entry_at: datetime, exit_at: datetime, kind: str, vehicle_type: str,
              tariff: Tariff | None = None) -> Liquidation:
    if exit_at < entry_at:
        raise BusinessError("La salida no puede ser anterior a la entrada.")
    minutes = int((exit_at - entry_at).total_seconds() // 60)
    entry_local = to_local(entry_at)
    tariff = tariff or select_tariff(kind, vehicle_type, entry_local.date())
    if tariff is None:
        raise BusinessError("No hay una tarifa activa configurada para este tipo de usuario y vehículo.")

    detail = {"tariff": tariff.name, "tariff_id": tariff.id, "minutes": minutes, "grace_minutes": tariff.grace_minutes,
              "days": 0, "days_amount": 0, "remainder_minutes": 0, "day_minutes": 0, "night_minutes": 0,
              "remainder_amount": 0, "subtotal": 0, "caps": []}
    if minutes <= tariff.grace_minutes:
        detail["note"] = "Dentro del tiempo de gracia"
        return Liquidation(0, minutes, tariff, detail)

    days, rem = divmod(minutes, 1440)
    hourly = tariff.hourly_rate
    day_cost_unit = tariff.daily_rate if tariff.daily_rate else _bill(1440, hourly, tariff.fraction_minutes,
                                                                      tariff.fraction_rate)
    days_amount = days * day_cost_unit

    night_minutes = 0
    has_night = tariff.night_start and tariff.night_end and tariff.night_hourly_rate is not None
    if has_night and rem:
        start_local = entry_local + timedelta(days=days)
        for i in range(rem):
            if _is_night((start_local + timedelta(minutes=i)).time(), tariff.night_start, tariff.night_end):
                night_minutes += 1
    day_minutes = rem - night_minutes

    night_frac_rate = None
    if tariff.fraction_rate and hourly:
        night_frac_rate = round(tariff.fraction_rate * (tariff.night_hourly_rate or 0) / hourly)
    rem_amount = _bill(day_minutes, hourly, tariff.fraction_minutes, tariff.fraction_rate)
    if night_minutes:
        rem_amount += _bill(night_minutes, tariff.night_hourly_rate, tariff.fraction_minutes, night_frac_rate)

    if tariff.daily_rate and rem_amount > tariff.daily_rate:
        rem_amount = tariff.daily_rate
        detail["caps"].append("Tope por día aplicado al tiempo restante")

    total = days_amount + rem_amount
    detail.update(days=days, days_amount=days_amount, remainder_minutes=rem, day_minutes=day_minutes,
                  night_minutes=night_minutes, remainder_amount=rem_amount, subtotal=total)
    if tariff.max_charge is not None and total > tariff.max_charge:
        total = tariff.max_charge
        detail["caps"].append("Tope máximo de cobro aplicado")
    detail["total"] = total
    return Liquidation(total, minutes, tariff, detail)
