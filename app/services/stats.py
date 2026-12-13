"""Indicadores del dashboard."""
from datetime import timedelta

from sqlalchemy import func, select

from ..extensions import db
from ..models import AccessSession, Charge, ParkingSpace, Payment
from ..utils import day_bounds, local_today, to_local, utcnow


def _paid_between(start, end) -> int:
    stmt = select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.status == "valid", Payment.paid_at >= start,
                                                                      Payment.paid_at < end)
    return db.session.scalar(stmt) or 0


def kpis() -> dict:
    today = local_today()
    d0, d1 = day_bounds(today)
    m0 = day_bounds(today.replace(day=1))[0]
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    m1 = day_bounds(next_month)[0]

    total = db.session.scalar(select(func.count(ParkingSpace.id)))
    out_of_service = db.session.scalar(select(func.count(ParkingSpace.id)).where(ParkingSpace.status == "out_of_service"))
    occupied = db.session.scalar(select(func.count(func.distinct(AccessSession.space_id))).where(
        AccessSession.exit_at.is_(None), AccessSession.space_id.is_not(None)))
    reserved = db.session.scalar(select(func.count(ParkingSpace.id)).where(
        ParkingSpace.status == "reserved",
        ParkingSpace.id.not_in(select(AccessSession.space_id).where(AccessSession.exit_at.is_(None),
                                                                       AccessSession.space_id.is_not(None)))))
    usable = max(total - out_of_service, 0)
    available = max(usable - occupied - reserved, 0)
    inside = db.session.scalar(select(func.count(AccessSession.id)).where(AccessSession.exit_at.is_(None)))
    visitors_today = db.session.scalar(select(func.count(AccessSession.id)).where(
        AccessSession.kind == "visitor", AccessSession.entry_at >= d0, AccessSession.entry_at < d1))
    visitors_inside = db.session.scalar(select(func.count(AccessSession.id)).where(
        AccessSession.kind == "visitor", AccessSession.exit_at.is_(None)))
    avg_min = db.session.scalar(select(func.avg(AccessSession.minutes)).where(
        AccessSession.exit_at.is_not(None), AccessSession.entry_at >= day_bounds(today - timedelta(days=29))[0]))

    pend_rows = db.session.scalars(select(Charge).where(Charge.status == "pending")).all()
    pending_total = sum(c.balance for c in pend_rows)
    overdue = [c for c in pend_rows if c.display_status == "overdue"]

    return {
        "total": total, "occupied": occupied, "available": available, "reserved": reserved,
        "out_of_service": out_of_service, "inside": inside,
        "income_today": _paid_between(d0, d1), "income_month": _paid_between(m0, m1),
        "pending_total": pending_total, "pending_count": len(pend_rows),
        "overdue_total": sum(c.balance for c in overdue), "overdue_count": len(overdue),
        "visitors_today": visitors_today, "visitors_inside": visitors_inside,
        "avg_minutes": int(avg_min) if avg_min else 0,
        "occupancy_pct": round(occupied / usable * 100, 1) if usable else 0.0,
    }


def income_series(days: int = 14) -> dict:
    today = local_today()
    labels, values = [], []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        s, e = day_bounds(d)
        labels.append(d.strftime("%d/%m"))
        values.append(_paid_between(s, e))
    return {"labels": labels, "values": values}


def entries_by_hour(days: int = 14) -> dict:
    start = day_bounds(local_today() - timedelta(days=days - 1))[0]
    counts = [0] * 24
    for (entry_at,) in db.session.execute(select(AccessSession.entry_at).where(AccessSession.entry_at >= start)):
        counts[to_local(entry_at).hour] += 1
    return {"labels": [f"{h:02d}h" for h in range(24)], "values": counts}


def occupancy_series() -> dict:
    """Ocupación por hora (hoy), calculada con las sesiones solapadas."""
    today = local_today()
    start, _ = day_bounds(today)
    now = utcnow()
    total = db.session.scalar(select(func.count(ParkingSpace.id))) or 1
    sessions = db.session.execute(select(AccessSession.entry_at, AccessSession.exit_at).where(
        AccessSession.entry_at < now, (AccessSession.exit_at.is_(None)) | (AccessSession.exit_at >= start))).all()
    labels, values = [], []
    now_local_hour = to_local(now).hour
    for h in range(now_local_hour + 1):
        t = start + timedelta(hours=h)
        t = min(t + timedelta(minutes=59), now) if h == now_local_hour else t + timedelta(minutes=30)
        n = sum(1 for en, ex in sessions if en <= t and (ex is None or ex > t))
        labels.append(f"{h:02d}:00")
        values.append(round(n / total * 100, 1))
    return {"labels": labels, "values": values}


def method_breakdown(days: int = 30) -> dict:
    start = day_bounds(local_today() - timedelta(days=days - 1))[0]
    rows = db.session.execute(select(Payment.method, func.sum(Payment.amount)).where(
        Payment.status == "valid", Payment.paid_at >= start).group_by(Payment.method)).all()
    return {m: int(v) for m, v in rows}
