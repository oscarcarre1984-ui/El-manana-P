"""Generación de reportes: consultas compartidas entre la vista HTML, Excel y PDF."""
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select

from .. import constants as C
from ..extensions import db
from ..models import (AccessSession, AuditLog, Charge, ParkingSpace, Payment, Resident, Vehicle)
from ..utils import day_bounds, fmt_dt, fmt_minutes, fmt_money, normalize_plate, utcnow

MAX_ROWS = 20000


class Report:
    def __init__(self, key, title, columns, rows, summary=None, money_cols=()):
        self.key, self.title, self.columns, self.rows = key, title, columns, rows
        self.summary = summary or []
        self.money_cols = set(money_cols)


def _range(d_from: date | None, d_to: date | None):
    start = day_bounds(d_from)[0] if d_from else None
    end = day_bounds(d_to)[1] if d_to else None
    return start, end


def _between(col, start, end):
    conds = []
    if start:
        conds.append(col >= start)
    if end:
        conds.append(col < end)
    return conds


# --------------------------------------------------------------------------- reportes
def r_access(d_from, d_to, plate=None, **_):
    start, end = _range(d_from, d_to)
    stmt = select(AccessSession).where(*_between(AccessSession.entry_at, start, end)).order_by(
        AccessSession.entry_at.desc()).limit(MAX_ROWS)
    if plate:
        stmt = stmt.where(AccessSession.plate.contains(plate))
    rows = [[s.plate, s.kind_label, s.resident.full_name if s.resident else (s.visitor_name or "—"),
             s.space.code if s.space else "—", fmt_dt(s.entry_at), fmt_dt(s.exit_at) if s.exit_at else "Dentro",
             fmt_minutes(s.elapsed_minutes), s.entry_by, s.exit_by or "—"] for s in db.session.scalars(stmt)]
    return Report("access", "Registro de entradas y salidas",
                  ["Placa", "Tipo", "Residente / Visitante", "Parqueadero", "Entrada", "Salida", "Permanencia",
                   "Registró entrada", "Registró salida"], rows, [("Movimientos", len(rows))])


def r_vehicles(**_):
    rows = []
    for v in db.session.scalars(select(Vehicle).join(Resident).order_by(Resident.full_name, Vehicle.plate)):
        r = v.resident
        rows.append([r.full_name, r.tower or "—", r.unit, v.plate, v.type_label, v.brand or "—", v.color or "—",
                     v.space.code if v.space else "—", C.REGISTRY_STATUS[v.status]])
    return Report("vehicles", "Vehículos por residente",
                  ["Residente", "Torre/Bloque", "Apto/Casa", "Placa", "Tipo", "Marca", "Color", "Parqueadero",
                   "Estado"], rows, [("Vehículos", len(rows))])


def r_occupancy(**_):
    rows, occ = [], 0
    for s in db.session.scalars(select(ParkingSpace).order_by(ParkingSpace.code)):
        sess = s.open_session
        occ += 1 if sess else 0
        rows.append([s.code, s.location, s.type_label, s.category_label, C.SPACE_STATUS[s.effective_status],
                     sess.plate if sess else "—", fmt_dt(sess.entry_at) if sess else "—"])
    total = len(rows)
    return Report("occupancy", "Ocupación de parqueaderos",
                  ["Código", "Ubicación", "Tipo", "Categoría", "Estado", "Placa actual", "Desde"], rows,
                  [("Total", total), ("Ocupados", occ), ("Ocupación", f"{(occ / total * 100 if total else 0):.1f}%")])


def r_collections(d_from, d_to, **_):
    start, end = _range(d_from, d_to)
    stmt = select(Payment).where(Payment.status == "valid", *_between(Payment.paid_at, start, end)).order_by(
        Payment.paid_at).limit(MAX_ROWS)
    rows, total = [], 0
    by_method = {}
    for p in db.session.scalars(stmt):
        total += p.amount
        by_method[p.method] = by_method.get(p.method, 0) + p.amount
        rows.append([p.receipt_number, fmt_dt(p.paid_at), p.charge.plate, p.charge.number, p.method_label,
                     p.reference or "—", p.received_by, "Sí" if p.reconciled else "No", p.amount])
    summary = [("Pagos", len(rows)), ("Total recaudado", fmt_money(total))] + [
        (C.PAYMENT_METHODS[m], fmt_money(v)) for m, v in by_method.items()]
    return Report("collections", "Recaudo por período",
                  ["Recibo", "Fecha", "Placa", "Cobro", "Medio", "Referencia", "Recaudó", "Conciliado", "Valor"],
                  rows, summary, money_cols={8})


def r_receivables(**_):
    rows, total = [], 0
    charges = db.session.scalars(select(Charge).where(Charge.status == "pending").order_by(Charge.due_date)).all()
    for c in charges:
        total += c.balance
        rows.append([c.number, c.resident.full_name if c.resident else "Visitante", c.plate, c.concept,
                     c.due_date.strftime("%d/%m/%Y"), c.status_label, c.balance])
    return Report("receivables", "Cartera pendiente", ["Cobro", "Residente", "Placa", "Concepto", "Vence", "Estado",
                                                       "Saldo"], rows,
                  [("Cobros pendientes", len(rows)), ("Cartera total", fmt_money(total))], money_cols={6})


def r_payments(d_from, d_to, plate=None, resident_id=None, **_):
    start, end = _range(d_from, d_to)
    stmt = select(Payment).join(Charge).where(*_between(Payment.paid_at, start, end)).order_by(
        Payment.paid_at.desc()).limit(MAX_ROWS)
    if plate:
        stmt = stmt.where(Charge.plate.contains(plate))
    if resident_id:
        stmt = stmt.where(Charge.resident_id == resident_id)
    rows = [[p.receipt_number, fmt_dt(p.paid_at), p.charge.plate,
             p.charge.resident.full_name if p.charge.resident else "Visitante", p.method_label, p.reference or "—",
             p.received_by, "Válido" if p.status == "valid" else "Anulado", p.amount]
            for p in db.session.scalars(stmt)]
    return Report("payments", "Historial de pagos",
                  ["Recibo", "Fecha", "Placa", "Residente", "Medio", "Referencia", "Recaudó", "Estado", "Valor"], rows,
                  [("Pagos", len(rows))], money_cols={8})


def r_plate(d_from, d_to, plate=None, **_):
    plate = normalize_plate(plate)
    rep = r_access(d_from, d_to, plate=plate or "__none__")
    rep.key, rep.title = "plate", f"Movimientos por placa{' ' + plate if plate else ''}"
    return rep


def r_activity(d_from, d_to, **_):
    start, end = _range(d_from, d_to)
    stmt = select(AuditLog).where(*_between(AuditLog.at, start, end)).order_by(AuditLog.id.desc()).limit(MAX_ROWS)
    rows = [[fmt_dt(a.at, True), a.username, a.action, a.entity or "—", a.entity_id or "—", a.details or "—",
             a.ip or "—"] for a in db.session.scalars(stmt)]
    return Report("activity", "Actividad de usuarios (auditoría)",
                  ["Fecha", "Usuario", "Acción", "Entidad", "ID", "Detalle", "IP"], rows, [("Eventos", len(rows))])


REPORTS = {
    "access": ("Entradas y salidas", r_access, {"dates"}),
    "vehicles": ("Vehículos por residente", r_vehicles, set()),
    "occupancy": ("Ocupación de parqueaderos", r_occupancy, set()),
    "collections": ("Recaudo por período", r_collections, {"dates"}),
    "receivables": ("Cartera pendiente", r_receivables, set()),
    "payments": ("Historial de pagos", r_payments, {"dates", "plate"}),
    "plate": ("Movimientos por placa", r_plate, {"dates", "plate"}),
    "activity": ("Actividad de usuarios", r_activity, {"dates"}),
}


def build(key: str, **params) -> Report:
    return REPORTS[key][1](**params)


# --------------------------------------------------------------------------- exportación
def _cell(report, ci, value):
    return fmt_money(value) if ci in report.money_cols and isinstance(value, int) else value


def to_excel(report: Report, subtitle: str = "") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = report.title[:31]
    ws["A1"] = report.title
    ws["A1"].font = Font(bold=True, size=14, color="1F4E8C")
    ws["A2"] = f"Generado: {fmt_dt(utcnow())} {subtitle}".strip()
    row = 3
    for k, v in report.summary:
        ws.cell(row=row, column=1, value=k).font = Font(bold=True)
        ws.cell(row=row, column=2, value=v)
        row += 1
    row += 1
    for i, col in enumerate(report.columns, 1):
        c = ws.cell(row=row, column=i, value=col)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E8C")
        c.alignment = Alignment(horizontal="center")
    header_row = row
    for r in report.rows:
        row += 1
        for i, v in enumerate(r):
            # Evita inyección de fórmulas en Excel
            if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
                v = "'" + v
            c = ws.cell(row=row, column=i + 1, value=v)
            if i in report.money_cols:
                c.number_format = '"$" #,##0'
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    for i, col in enumerate(report.columns, 1):
        width = max([len(str(col))] + [len(str(r[i - 1])) for r in report.rows[:200]]) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(width, 60)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_pdf(report: Report, subtitle: str = "") -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=1.2 * cm, rightMargin=1.2 * cm,
                            topMargin=1.2 * cm, bottomMargin=1.2 * cm, title=report.title)
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7, leading=8.5)
    story = [Paragraph(report.title, styles["Title"]),
             Paragraph(f"Generado: {fmt_dt(utcnow())} {subtitle}".strip(), styles["Normal"]), Spacer(1, 6)]
    for k, v in report.summary:
        story.append(Paragraph(f"<b>{k}:</b> {v}", styles["Normal"]))
    story.append(Spacer(1, 8))
    data = [[Paragraph(f"<b>{c}</b>", small) for c in report.columns]]
    from xml.sax.saxutils import escape
    for r in report.rows:
        data.append([Paragraph(escape(str(_cell(report, i, v))), small) for i, v in enumerate(r)])
    if len(data) == 1:
        story.append(Paragraph("Sin registros para los filtros seleccionados.", styles["Normal"]))
    else:
        t = Table(data, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f4e8c")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f5f8")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d0d5dd")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(t)
    doc.build(story)
    return buf.getvalue()


def receipt_pdf(payment: Payment) -> bytes:
    """Comprobante en PDF con la identidad configurada (logo, NIT, dirección, pie) y formato tiquete o carta."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image
    from xml.sax.saxutils import escape
    from . import settings as cfg
    ch = payment.charge
    cfgv = cfg.all_settings()
    ticket = cfgv["receipt_format"] != "carta"
    page = (8 * cm, 20 * cm) if ticket else (14 * cm, 21 * cm)
    margin = 0.35 * cm if ticket else 1 * cm
    inner = page[0] - 2 * margin
    label_w = inner * (0.38 if ticket else 0.33)
    size = 7.5 if ticket else 9
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=margin,
                            bottomMargin=margin, title=f"Comprobante {payment.receipt_number}")
    st = getSampleStyleSheet()
    center = ParagraphStyle("c", parent=st["Normal"], alignment=1, fontSize=size)
    title = ParagraphStyle("t", parent=st["Title"], fontSize=12 if ticket else 16, leading=15 if ticket else 19)
    body = ParagraphStyle("b", parent=st["BodyText"], fontSize=size, leading=size + 2)
    story = []
    logo = cfg.logo_path()
    if logo:
        w, h = ImageReader(str(logo)).getSize()
        box = 2.2 * cm if ticket else 2.8 * cm
        scale = min(box / w, box / h)
        img = Image(str(logo), width=w * scale, height=h * scale)
        img.hAlign = "CENTER"
        story += [img, Spacer(1, 4)]
    story.append(Paragraph(escape(cfgv["org_name"]), title))
    head = [x for x in (f"NIT {cfgv['org_nit']}" if cfgv["org_nit"] else "", cfgv["org_address"], cfgv["org_city"],
                        f"Tel. {cfgv['org_phone']}" if cfgv["org_phone"] else "") if x]
    if head:
        story.append(Paragraph(escape(" · ".join(head)), center))
    story += [Spacer(1, 4), Paragraph("<b>Comprobante de pago de parqueadero</b>", center), Spacer(1, 6)]
    rows = [["Comprobante", payment.receipt_number], ["Fecha", fmt_dt(payment.paid_at, True)],
            ["Cobro", ch.number], ["Placa", ch.plate],
            ["Residente", Paragraph(escape(ch.resident.full_name if ch.resident else "Visitante"), body)],
            ["Concepto", Paragraph(escape(ch.concept), body)],
            ["Medio de pago", payment.method_label], ["Referencia", payment.reference or "—"],
            ["Recaudado por", payment.received_by], ["Valor pagado", fmt_money(payment.amount)],
            ["Saldo del cobro", fmt_money(ch.balance)],
            ["Estado", "VÁLIDO" if payment.status == "valid" else "ANULADO"]]
    t = Table(rows, colWidths=[label_w, inner - label_w])
    t.setStyle(TableStyle([("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), size),
                           ("FONTNAME", (1, 9), (1, 9), "Helvetica-Bold"),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#d0d5dd")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(t)
    if cfgv["receipt_footer"]:
        story += [Spacer(1, 8), Paragraph(escape(cfgv["receipt_footer"]), center)]
    story += [Spacer(1, 8), Paragraph(f"<font size=6 color='#667085'>Huella de integridad: "
                                      f"{payment.record_hash[:24]}</font>", center)]
    doc.build(story)
    return buf.getvalue()
