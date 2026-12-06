import io
from datetime import datetime

from flask import Blueprint, render_template, request, send_file
from flask_login import login_required
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from .models import db, Contrato, EstadoPago, Alerta, MESES
from .excel_parser import CAMPOS, ETIQUETAS_TXT

bp = Blueprint("reportes", __name__)

PALETA = ["#2563eb", "#16a34a", "#d97706", "#9333ea", "#dc2626", "#0891b2", "#4b5563", "#db2777"]


def _anios():
    return sorted({a for (a,) in db.session.query(EstadoPago.anio).distinct()}, reverse=True)


def _matriz(anio):
    """contrato -> {mes: EstadoPago} para el año."""
    eps = EstadoPago.query.filter_by(anio=anio).all()
    m = {}
    for ep in eps:
        m.setdefault(ep.contrato_id, {})[ep.mes] = ep
    return m


def _alertas_abiertas_por_ep(ids):
    if not ids:
        return {}
    filas = (db.session.query(Alerta.estado_pago_id, Alerta.severidad, db.func.count())
             .filter(Alerta.estado_pago_id.in_(ids), Alerta.resuelta.is_(False))
             .group_by(Alerta.estado_pago_id, Alerta.severidad).all())
    res = {}
    for eid, sev, n in filas:
        res.setdefault(eid, {})[sev] = n
    return res


def _meses_faltantes(contrato, por_mes, anio):
    """Meses del año sin EP, entre el primer EP del contrato y el último (o el mes actual si sigue vigente)."""
    todos = contrato.estados_ordenados()
    if not todos:
        return set()
    inicio = todos[0].clave_periodo
    hoy = datetime.now()
    fin = todos[-1].clave_periodo
    if contrato.activo:
        fin = max(fin, hoy.year * 12 + hoy.month - 2)  # hasta el mes anterior al actual
    faltan = set()
    for mes in range(1, 13):
        k = anio * 12 + mes - 1
        if inicio <= k <= fin and mes not in por_mes:
            faltan.add(mes)
    return faltan


@bp.route("/panel")
@login_required
def dashboard():
    anios = _anios()
    anio = request.args.get("anio", type=int) or (anios[0] if anios else datetime.now().year)
    contratos = Contrato.query.order_by(Contrato.codigo).all()
    matriz = _matriz(anio)
    ids = [ep.id for d in matriz.values() for ep in d.values()]
    alertas_ep = _alertas_abiertas_por_ep(ids)
    contratos_anio = [c for c in contratos if c.id in matriz or c.activo]
    faltantes = {c.id: _meses_faltantes(c, matriz.get(c.id, {}), anio) for c in contratos_anio}

    series = []
    for i, c in enumerate([c for c in contratos_anio if c.id in matriz]):
        series.append({"label": c.codigo, "color": PALETA[i % len(PALETA)],
                       "data": [round(matriz[c.id][m].monto_periodo or 0) if m in matriz[c.id] else 0
                                for m in range(1, 13)]})
    total_anio = sum(ep.monto_periodo or 0 for d in matriz.values() for ep in d.values())
    abiertas = Alerta.query.filter_by(resuelta=False)
    kpis = {
        "contratos": sum(1 for c in contratos if c.activo),
        "eps": len(ids),
        "monto_anio": total_anio,
        "alertas": abiertas.count(),
        "criticas": abiertas.filter_by(severidad="critica").count(),
        "faltantes": sum(len(v) for v in faltantes.values()),
    }
    ultimas = EstadoPago.query.order_by(EstadoPago.creado.desc()).limit(8).all()
    criticas = (Alerta.query.filter_by(resuelta=False, severidad="critica").join(EstadoPago)
                .order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).limit(8).all())
    return render_template("reportes/dashboard.html", anio=anio, anios=anios or [anio], kpis=kpis,
                           contratos=contratos_anio, matriz=matriz, alertas_ep=alertas_ep, faltantes=faltantes,
                           series=series, meses_cortos=[m[:3] for m in MESES], ultimas=ultimas, criticas=criticas)


def _datos_contrato(c):
    eps = c.estados_ordenados()
    alertas_ep = _alertas_abiertas_por_ep([e.id for e in eps])
    base = c.monto_contrato or (eps[-1].monto_contrato if eps else None)
    filas = []
    for ep in eps:
        r = ep.resumen
        filas.append({"ep": ep, "avance": (ep.monto_acumulado / base * 100) if base else None,
                      "reajuste": r.get("reajuste_ep"), "neto": r.get("total_neto"),
                      "facturar": r.get("total_facturar"), "alertas": alertas_ep.get(ep.id, {})})
    # Evolución por partida (monto del período por mes)
    partidas, columnas = {}, []
    for ep in eps:
        columnas.append(ep)
        for p in ep.partidas.filter_by(tipo_fila="partida").all():
            fila = partidas.setdefault(p.clave, {"item": p.item, "descripcion": p.descripcion,
                                                  "contrato": p.monto_contrato, "meses": {}})
            fila["meses"][ep.id] = p.monto_periodo
            fila["acumulado"] = p.monto_acumulado
            fila["contrato"] = p.monto_contrato
    return eps, filas, base, list(partidas.values()), columnas


@bp.route("/contratos/<int:cid>")
@login_required
def contrato(cid):
    c = db.get_or_404(Contrato, cid)
    eps, filas, base, partidas, columnas = _datos_contrato(c)
    grafico = {"labels": [f"{MESES[e.mes - 1][:3]} {e.anio}" for e in eps],
               "periodo": [round(e.monto_periodo or 0) for e in eps],
               "acumulado": [round(e.monto_acumulado or 0) for e in eps],
               "base": round(base) if base else None}
    return render_template("reportes/contrato.html", c=c, filas=filas, base=base, grafico=grafico,
                           partidas=partidas, columnas=columnas)


# ---------------- Exportaciones a Excel ----------------
_ENC = Font(bold=True, color="FFFFFF")
_FONDO = PatternFill("solid", fgColor="1F3A5F")
_MONEDA = '#,##0;[Red]-#,##0'


def _hoja(ws, encabezados, filas, anchos=None, formatos=None):
    ws.append(encabezados)
    for c in ws[1]:
        c.font, c.fill = _ENC, _FONDO
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for f in filas:
        ws.append(f)
    for i, _ in enumerate(encabezados, start=1):
        ws.column_dimensions[get_column_letter(i)].width = (anchos or {}).get(i, 16)
    for col, fmt in (formatos or {}).items():
        for row in ws.iter_rows(min_row=2, min_col=col, max_col=col):
            for cell in row:
                cell.number_format = fmt
    ws.freeze_panes = "A2"


def _enviar(wb, nombre):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, download_name=nombre, as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _filas_alertas(alertas):
    return [[f"{a.estado_pago.contrato.codigo}", a.estado_pago.periodo, a.severidad, a.tipo, a.item or "",
             a.mensaje, a.valor_esperado, a.valor_encontrado, a.diferencia, "Sí" if a.resuelta else "No",
             a.comentario or ""] for a in alertas]


_ENC_ALERTAS = ["Contrato", "Período", "Severidad", "Tipo", "Ítem", "Detalle", "Esperado", "Encontrado",
                "Diferencia", "Resuelta", "Comentario"]


@bp.route("/contratos/<int:cid>/exportar")
@login_required
def exportar_contrato(cid):
    c = db.get_or_404(Contrato, cid)
    eps, filas, base, partidas, columnas = _datos_contrato(c)
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    claves = list(ETIQUETAS_TXT)
    _hoja(ws, ["Período", "N° EP", "Estado", "Acumulado anterior", "Monto período", "Acumulado",
               "% Avance", "Alertas abiertas"] + [ETIQUETAS_TXT[k] for k in claves],
          [[f["ep"].periodo, f["ep"].numero, f["ep"].estado, f["ep"].monto_anterior, f["ep"].monto_periodo,
            f["ep"].monto_acumulado, (f["avance"] or 0) / 100, sum(f["alertas"].values())]
           + [f["ep"].resumen.get(k) for k in claves] for f in filas],
          {1: 18}, {**{i: _MONEDA for i in (4, 5, 6)}, 7: "0.0%", **{i: _MONEDA for i in range(9, 9 + len(claves))}})
    ws2 = wb.create_sheet("Partidas por mes")
    _hoja(ws2, ["Ítem", "Descripción", "Monto contrato"] + [f"{MESES[e.mes - 1][:3]} {e.anio}" for e in columnas]
          + ["Acumulado", "% Avance"],
          [[p["item"], p["descripcion"], p["contrato"]] + [p["meses"].get(e.id) for e in columnas]
           + [p.get("acumulado"), (p.get("acumulado") or 0) / p["contrato"] if p["contrato"] else None]
           for p in partidas],
          {2: 45}, {**{i: _MONEDA for i in range(3, 5 + len(columnas))}, 5 + len(columnas): "0.0%"})
    ws3 = wb.create_sheet("Alertas")
    alertas = (Alerta.query.join(EstadoPago).filter(EstadoPago.contrato_id == c.id)
               .order_by(EstadoPago.anio, EstadoPago.mes).all())
    _hoja(ws3, _ENC_ALERTAS, _filas_alertas(alertas), {6: 90}, {7: _MONEDA, 8: _MONEDA, 9: _MONEDA})
    return _enviar(wb, f"Reporte_{c.codigo}_{datetime.now():%Y%m%d}.xlsx")


@bp.route("/estados/<int:eid>/exportar")
@login_required
def exportar_ep(eid):
    ep = db.get_or_404(EstadoPago, eid)
    wb = Workbook()
    ws = wb.active
    ws.title = "Partidas"
    campos = [c for c, _ in CAMPOS]
    _hoja(ws, ["Fila Excel", "Tipo"] + [n for _, n in CAMPOS],
          [[p.fila_excel, p.tipo_fila] + [getattr(p, c) for c in campos] for p in ep.partidas.all()],
          {4: 45}, {i: _MONEDA for i in (7, 8, 12, 13, 14)})
    ws2 = wb.create_sheet("Carátula")
    _hoja(ws2, ["Concepto", "Valor"], [[ETIQUETAS_TXT.get(k, k), v] for k, v in ep.resumen.items()],
          {1: 40, 2: 20}, {2: _MONEDA})
    ws3 = wb.create_sheet("Alertas")
    _hoja(ws3, _ENC_ALERTAS, _filas_alertas(ep.alertas.all()), {6: 90}, {7: _MONEDA, 8: _MONEDA, 9: _MONEDA})
    return _enviar(wb, f"EP_{ep.contrato.codigo}_{ep.anio}_{ep.mes:02d}.xlsx")


@bp.route("/panel/exportar")
@login_required
def exportar_anio():
    anio = request.args.get("anio", type=int) or datetime.now().year
    matriz = _matriz(anio)
    contratos = Contrato.query.filter(Contrato.id.in_(list(matriz) or [0])).order_by(Contrato.codigo).all()
    wb = Workbook()
    ws = wb.active
    ws.title = f"Montos {anio}"
    _hoja(ws, ["Contrato", "Nombre"] + MESES + ["Total"],
          [[c.codigo, c.nombre] + [matriz[c.id][m].monto_periodo if m in matriz[c.id] else None
                                   for m in range(1, 13)]
           + [sum(ep.monto_periodo or 0 for ep in matriz[c.id].values())] for c in contratos],
          {2: 40}, {i: _MONEDA for i in range(3, 16)})
    ws2 = wb.create_sheet("Alertas abiertas")
    alertas = (Alerta.query.join(EstadoPago).filter(EstadoPago.anio == anio, Alerta.resuelta.is_(False))
               .order_by(EstadoPago.mes).all())
    _hoja(ws2, _ENC_ALERTAS, _filas_alertas(alertas), {6: 90}, {7: _MONEDA, 8: _MONEDA, 9: _MONEDA})
    return _enviar(wb, f"Estados_de_pago_{anio}.xlsx")
