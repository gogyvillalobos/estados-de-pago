import io
from datetime import datetime

from flask import Blueprint, render_template, request, send_file
from flask_login import login_required, current_user
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from .models import db, Contrato, EstadoPago, Alerta, MESES, ESTADOS_EP, PLAZOS_FLUJO, config_get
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
        base = c.monto_contrato
        series.append({"label": c.codigo, "nombre": c.nombre, "slot": i,
                       "data": [round(matriz[c.id][m].monto_periodo or 0) if m in matriz[c.id] else None
                                for m in range(1, 13)],
                       "ids": [matriz[c.id][m].id if m in matriz[c.id] else None for m in range(1, 13)],
                       "avance": [round(matriz[c.id][m].monto_acumulado / base * 100, 1)
                                  if m in matriz[c.id] and base else None for m in range(1, 13)]})
    from .analisis import serie_reajustes
    for i, c in enumerate([c for c in contratos_anio if c.id in matriz]):
        filas_r = {r["ep"].mes: r for r in serie_reajustes([matriz[c.id][m] for m in sorted(matriz[c.id])])}
        series[i]["reaj_mes"] = [round(filas_r[m]["mes"]) if m in filas_r else None for m in range(1, 13)]
        series[i]["reaj_acum"] = [round(filas_r[m]["acumulado"]) if m in filas_r else None for m in range(1, 13)]
    hay_reajustes = any(v for s in series for v in s["reaj_mes"] if v)
    total_reaj = sum(v or 0 for s in series for v in s["reaj_mes"])
    total_anio = sum(ep.monto_periodo or 0 for d in matriz.values() for ep in d.values())
    abiertas = Alerta.query.filter_by(resuelta=False)
    sev = dict(db.session.query(Alerta.severidad, db.func.count()).filter(Alerta.resuelta.is_(False))
               .group_by(Alerta.severidad).all())
    acumulado_total = 0
    for c in contratos:
        ult = c.estados.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).first()
        if ult and c.activo:
            acumulado_total += ult.monto_acumulado or 0
    kpis = {
        "sev": sev,
        "acumulado": acumulado_total,
        "contratos": sum(1 for c in contratos if c.activo),
        "eps": len(ids),
        "monto_anio": total_anio,
        "alertas": abiertas.count(),
        "criticas": abiertas.filter_by(severidad="critica").count(),
        "faltantes": sum(len(v) for v in faltantes.values()),
    }
    flujo, detenidos = flujo_aprobacion()
    boletas = sorted([c for c in Contrato.query.filter(Contrato.activo.is_(True), Contrato.boleta_vencimiento.isnot(None)).all()
                      if c.dias_boleta <= 60], key=lambda c: c.dias_boleta)
    sin_boleta = Contrato.query.filter(Contrato.activo.is_(True), Contrato.boleta_vencimiento.is_(None)).count()
    ultimas = EstadoPago.query.order_by(EstadoPago.creado.desc()).limit(8).all()
    criticas = (Alerta.query.filter_by(resuelta=False, severidad="critica").join(EstadoPago)
                .order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).limit(8).all())
    return render_template("reportes/dashboard.html", anio=anio, anios=anios or [anio], kpis=kpis,
                           contratos=contratos_anio, matriz=matriz, alertas_ep=alertas_ep, faltantes=faltantes,
                           series=series, meses_cortos=[m[:3] for m in MESES], ultimas=ultimas, criticas=criticas,
                           flujo=flujo, detenidos=detenidos, boletas=boletas, sin_boleta=sin_boleta,
                           hay_reajustes=hay_reajustes, total_reaj=total_reaj)


def plazos_flujo():
    return {**PLAZOS_FLUJO, **(config_get("plazos_flujo") or {})}


def flujo_aprobacion():
    """Conteo por estado y EP que superan el plazo del estado en que están."""
    plazos = plazos_flujo()
    conteo = {e: 0 for e in ESTADOS_EP}
    detenidos = []
    for ep in EstadoPago.query.filter(EstadoPago.estado != "Pagado").all():
        conteo[ep.estado] = conteo.get(ep.estado, 0) + 1
        limite = plazos.get(ep.estado)
        if limite and ep.dias_en_estado > limite:
            detenidos.append((ep, ep.dias_en_estado, limite))
    conteo["Pagado"] = EstadoPago.query.filter_by(estado="Pagado").count()
    detenidos.sort(key=lambda x: -(x[1] - x[2]))
    return conteo, detenidos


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
               "base": round(base) if base else None, "ids": [e.id for e in eps],
               "alertas": [sum(f["alertas"].values()) for f in filas]}
    top = sorted([p for p in partidas if p.get("acumulado")], key=lambda p: -(p["acumulado"] or 0))[:10]
    grafico["top"] = [{"label": f"{p['item'] or ''} {(p['descripcion'] or '')[:32]}".strip(), "item": p["item"] or p["descripcion"],
                       "acumulado": round(p["acumulado"]), "contrato": round(p["contrato"] or 0)} for p in top]
    ind = indicadores_contrato(c, eps)
    from .analisis import serie_reajustes
    reaj = serie_reajustes(eps)
    if any(r["mes"] or r["pct"] for r in reaj):
        grafico["reaj_mes"] = [round(r["mes"] or 0) for r in reaj]
        grafico["reaj_acum"] = [round(r["acumulado"] or 0) for r in reaj]
        grafico["reaj_pct"] = [r["pct"] for r in reaj]
    else:
        reaj = []
    from .gestion import componentes, evaluar_componentes, curva_s, trazabilidad
    comps = evaluar_componentes(componentes(c, eps), ind)
    grafico["comp"] = _grafico_componentes(comps, eps)
    grafico["curva"] = curva_s(c, eps, ind)
    grafico["plazo"] = ind["plazo"] if ind else None
    prog = c.programa
    grafico["prog_mes"] = [round(prog[f"{e.anio}-{e.mes:02d}"]) if f"{e.anio}-{e.mes:02d}" in prog else None for e in eps] if prog else None
    from .gestion import dotacion
    dot = dotacion(c, eps)
    if dot:
        top, resto = dot["filas"][:7], dot["filas"][7:]
        grafico["dot"] = [{"label": x["nombre"], "data": x["serie"]} for x in top]
        if resto:
            grafico["dot"].append({"label": f"Otros ({len(resto)})", "data": [round(sum(x["serie"][i] for x in resto), 2) for i in range(len(eps))]})
    return render_template("reportes/contrato.html", c=c, filas=filas, base=base, grafico=grafico,
                           partidas=partidas, columnas=columnas, ind=ind, reaj=reaj, comps=comps,
                           eventos=trazabilidad(c, 40), dot=dot)


def _grafico_componentes(comps, eps):
    """Datos para los gráficos de componentes: % avance y monto mensual (7 mayores + Otros)."""
    con_contrato = [x for x in comps if x["contratado"]]
    ordenados = sorted(comps, key=lambda x: -x["acumulado"])
    top, resto = ordenados[:7], ordenados[7:]
    mensual = [{"label": x["nombre"], "data": x["serie"]} for x in top]
    if resto:
        mensual.append({"label": f"Otros ({len(resto)})", "data": [sum(x["serie"][i] for x in resto) for i in range(len(eps))]})
    return {"avance": [{"label": x["nombre"], "avance": round(x["avance"], 1), "acumulado": round(x["acumulado"]),
                        "contratado": round(x["contratado"]), "clave": x["clave"]} for x in con_contrato],
            "mensual": mensual}


@bp.route("/control")
@login_required
def control():
    """Entrada directa al control de gestión del contrato principal."""
    from flask import redirect, url_for
    c = (Contrato.query.filter_by(activo=True).order_by(Contrato.creado).first()
         or Contrato.query.order_by(Contrato.creado).first())
    if not c:
        return redirect(url_for("reportes.dashboard"))
    return redirect(url_for("reportes.contrato", cid=c.id))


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


# ---------------- Buscador ----------------
def _filtros_busqueda():
    from .models import Partida
    a = request.args
    q = (a.get("q") or "").strip()
    cid = a.get("contrato", type=int)
    desde = a.get("desde") or ""   # AAAA-MM
    hasta = a.get("hasta") or ""
    con_monto = bool(a.get("con_monto"))
    consulta = (db.session.query(Partida, EstadoPago, Contrato)
                .join(EstadoPago, Partida.estado_pago_id == EstadoPago.id)
                .join(Contrato, EstadoPago.contrato_id == Contrato.id)
                .filter(Partida.tipo_fila == "partida"))
    if q:
        patron = f"%{q}%"
        consulta = consulta.filter(db.or_(Partida.descripcion.ilike(patron), Partida.item.ilike(patron)))
    if cid:
        consulta = consulta.filter(EstadoPago.contrato_id == cid)
    for valor, op in ((desde, ">="), (hasta, "<=")):
        try:
            y, m = (int(x) for x in valor.split("-")[:2])
        except ValueError:
            continue
        k = EstadoPago.anio * 12 + EstadoPago.mes
        consulta = consulta.filter(k >= y * 12 + m if op == ">=" else k <= y * 12 + m)
    if con_monto:
        consulta = consulta.filter(Partida.monto_periodo != 0, Partida.monto_periodo.isnot(None))
    consulta = consulta.order_by(Contrato.codigo, EstadoPago.anio, EstadoPago.mes, Partida.orden)
    return consulta, dict(q=q, contrato=cid, desde=desde, hasta=hasta, con_monto=con_monto)


@bp.route("/buscar")
@login_required
def buscar():
    from .models import Documento
    consulta, f = _filtros_busqueda()
    hay_filtro = any([f["q"], f["contrato"], f["desde"], f["hasta"], f["con_monto"]])
    filas = consulta.limit(1000).all() if hay_filtro else []
    total = len(filas)
    suma_periodo = sum((p.monto_periodo or 0) for p, _, _ in filas)
    docs = []
    if f["q"]:
        docs = (db.session.query(Documento.id, Documento.nombre, Documento.categoria, EstadoPago, Contrato, Documento.texto)
                .join(EstadoPago, Documento.estado_pago_id == EstadoPago.id)
                .join(Contrato, EstadoPago.contrato_id == Contrato.id)
                .filter(db.or_(Documento.nombre.ilike(f"%{f['q']}%"), Documento.ruta.ilike(f"%{f['q']}%"),
                               Documento.texto.ilike(f"%{f['q']}%")))
                .order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).limit(100).all())
        docs = [(d, _fragmento(d.texto, f["q"])) for d in docs]
    # Serie mensual de lo encontrado (para el gráfico)
    serie = {}
    for p, ep, c in filas:
        k = f"{ep.anio}-{ep.mes:02d}"
        serie[k] = serie.get(k, 0) + (p.monto_periodo or 0)
    serie = dict(sorted(serie.items()))
    return render_template("reportes/buscar.html", filas=filas, total=total, suma_periodo=suma_periodo, docs=docs,
                           f=f, hay_filtro=hay_filtro, serie=serie,
                           contratos=Contrato.query.order_by(Contrato.codigo).all())


@bp.route("/buscar/exportar")
@login_required
def buscar_exportar():
    consulta, f = _filtros_busqueda()
    filas = consulta.limit(20000).all()
    wb = Workbook()
    _hoja(wb.active, ["Contrato", "Período", "N° EP", "Ítem", "Descripción", "Unidad", "Monto contrato",
                      "Cant. período", "Monto período", "Acumulado", "% avance"],
          [[c.codigo, ep.periodo, ep.numero, p.item, p.descripcion, p.unidad, p.monto_contrato, p.cant_periodo,
            p.monto_periodo, p.monto_acumulado,
            (p.monto_acumulado or 0) / p.monto_contrato if p.monto_contrato else None] for p, ep, c in filas],
          {5: 45}, {7: _MONEDA, 9: _MONEDA, 10: _MONEDA, 11: "0.0%"})
    return _enviar(wb, f"Busqueda_partidas_{datetime.now():%Y%m%d}.xlsx")


# ---------------- Estadísticas ----------------
def _fragmento(texto, q, ancho=90):
    """Trozo del texto del documento alrededor de lo buscado."""
    if not texto or not q:
        return None
    i = texto.lower().find(q.lower())
    if i < 0:
        return None
    ini, fin = max(0, i - ancho), min(len(texto), i + len(q) + ancho)
    return (("…" if ini else "") + " ".join(texto[ini:i].split()), texto[i:i + len(q)],
            " ".join(texto[i + len(q):fin].split()) + ("…" if fin < len(texto) else ""))


def _fin_de_mes(anio, mes):
    from datetime import date
    import calendar
    return date(anio, mes, calendar.monthrange(anio, mes)[1])


def indicadores_contrato(c, eps=None):
    """Indicadores de ritmo de un contrato a partir de sus EP ordenados."""
    eps = eps if eps is not None else c.estados_ordenados()
    if not eps:
        return None
    ult = eps[-1]
    vigente = ult.resumen.get("valor_contrato_vigente") or c.monto_contrato or ult.monto_contrato
    ultimos = eps[-6:]
    promedio = sum(e.monto_periodo or 0 for e in ultimos) / len(ultimos)
    ind = {"contrato": c, "ultimo": ult, "vigente": vigente, "acumulado": ult.monto_acumulado,
           "avance": (ult.monto_acumulado / vigente * 100) if vigente else None, "promedio": promedio,
           "saldo": (vigente - ult.monto_acumulado) if vigente else None, "n_eps": len(eps),
           "reajustes": ult.resumen.get("reajustes_acumulados"),
           "plazo": None, "meses_restantes": None, "proyeccion": None, "agota": None}
    fin_ep = _fin_de_mes(ult.anio, ult.mes)
    if c.fecha_inicio and c.fecha_termino and c.fecha_termino > c.fecha_inicio:
        total_dias = (c.fecha_termino - c.fecha_inicio).days
        ind["plazo"] = max(0, min(100, (fin_ep - c.fecha_inicio).days / total_dias * 100))
        meses = max(0, (c.fecha_termino.year - ult.anio) * 12 + c.fecha_termino.month - ult.mes)
        ind["meses_restantes"] = meses
        ind["proyeccion"] = ult.monto_acumulado + promedio * meses
    from .gestion import programado_acumulado
    prog = programado_acumulado(c, ult.anio, ult.mes)
    ind["programado"] = prog
    ind["prog_pct"] = (prog / vigente * 100) if prog is not None and vigente else None
    ind["desvio_prog"] = (ult.monto_acumulado - prog) if prog is not None else None
    if ind["saldo"] is not None and promedio > 0:
        meses_agota = ind["saldo"] / promedio
        k = ult.anio * 12 + ult.mes - 1 + int(meses_agota)
        ind["agota"] = (k // 12, k % 12 + 1, meses_agota)
    return ind


@bp.route("/estadisticas")
@login_required
def estadisticas():
    from collections import Counter
    contratos = Contrato.query.order_by(Contrato.codigo).all()
    indicadores = [i for i in (indicadores_contrato(c) for c in contratos) if i]
    cid = request.args.get("contrato", type=int) or (indicadores[0]["contrato"].id if indicadores else None)
    sel = db.session.get(Contrato, cid) if cid else None
    graf = None
    if sel:
        eps = sel.estados_ordenados()
        ind = indicadores_contrato(sel, eps)
        vig = ind["vigente"] if ind else None
        etiquetas = [f"{MESES[e.mes - 1][:3]} {e.anio}" for e in eps]
        avance_plazo = []
        for e in eps:
            if sel.fecha_inicio and sel.fecha_termino and sel.fecha_termino > sel.fecha_inicio:
                d = (_fin_de_mes(e.anio, e.mes) - sel.fecha_inicio).days / (sel.fecha_termino - sel.fecha_inicio).days
                avance_plazo.append(round(max(0, min(1, d)) * 100, 1))
            else:
                avance_plazo.append(None)
        top = {}
        if eps:
            for p in eps[-1].partidas.filter_by(tipo_fila="partida").all():
                if p.monto_acumulado:
                    top[f"{p.item or ''} {(p.descripcion or '')[:30]}".strip()] = p.monto_acumulado
        top = sorted(top.items(), key=lambda x: -x[1])[:12]
        graf = {"labels": etiquetas,
                "avance": [round(e.monto_acumulado / vig * 100, 1) if vig else None for e in eps],
                "plazo": avance_plazo,
                "periodo": [round(e.monto_periodo or 0) for e in eps],
                "reajuste": [round(e.resumen.get("reajuste_ep") or 0) for e in eps],
                "top_labels": [t[0] for t in top], "top_valores": [round(t[1]) for t in top],
                "ids": [e.id for e in eps]}
    tipos = Counter(t for (t,) in db.session.query(Alerta.tipo).filter(Alerta.resuelta.is_(False)).all())
    return render_template("reportes/estadisticas.html", indicadores=indicadores, contratos=contratos, sel=sel,
                           graf=graf, tipos=sorted(tipos.items(), key=lambda x: -x[1]))


# ---------------- Informe mensual imprimible ----------------
@bp.route("/informe")
@login_required
def informe():
    from .models import Documento, CATEGORIAS_DOC
    from .analisis import fisico_financiero, reajuste_ep, NOMBRES_ALERTA
    ultimo = EstadoPago.query.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).first()
    anio = request.args.get("anio", type=int) or (ultimo.anio if ultimo else datetime.now().year)
    mes = request.args.get("mes", type=int) or (ultimo.mes if ultimo else datetime.now().month)
    cid = request.args.get("contrato", type=int)
    q = EstadoPago.query.filter_by(anio=anio, mes=mes).join(Contrato)
    if cid:
        q = q.filter(EstadoPago.contrato_id == cid)
    eps = q.order_by(Contrato.codigo).all()
    plazos = plazos_flujo()
    secciones = []
    for ep in eps:
        c = ep.contrato
        hist = c.estados_ordenados()
        hist = [e for e in hist if (e.anio, e.mes) <= (anio, mes)][-12:]
        orden = db.case((Alerta.severidad == "critica", 0), (Alerta.severidad == "advertencia", 1), else_=2)
        alertas = ep.alertas.filter_by(resuelta=False).order_by(orden, Alerta.id).all()
        presentes = {d.categoria for d in ep.documentos.with_entities(Documento.categoria).all()}
        brechas = sorted([f for f in fisico_financiero(ep.partidas.all()) if f["brecha"] is not None and abs(f["brecha"]) >= 5],
                         key=lambda f: -abs(f["brecha"]))[:8]
        secciones.append({
            "ep": ep, "c": c, "ind": indicadores_contrato(c, hist), "reaj": reajuste_ep(ep),
            "alertas": [a for a in alertas if a.severidad != "info"],
            "n_info": sum(1 for a in alertas if a.severidad == "info"),
            "docs": [(n, k in presentes) for k, n, req, _ in CATEGORIAS_DOC if req] if presentes else None,
            "brechas": brechas, "plazo": plazos.get(ep.estado),
            "graf": {"labels": [f"{MESES[e.mes - 1][:3]} {str(e.anio)[2:]}" for e in hist],
                     "periodo": [round(e.monto_periodo or 0) for e in hist]},
        })
    r = [s["ep"].resumen for s in secciones]
    totales = {"periodo": sum(s["ep"].monto_periodo or 0 for s in secciones),
               "reajuste": sum((s["reaj"] or {}).get("mes") or 0 for s in secciones),
               "facturar": sum(x.get("total_facturar") or 0 for x in r),
               "criticas": sum(1 for s in secciones for a in s["alertas"] if a.severidad == "critica"),
               "advertencias": sum(1 for s in secciones for a in s["alertas"] if a.severidad == "advertencia")}
    periodos = (db.session.query(EstadoPago.anio, EstadoPago.mes).distinct()
                .order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).all())
    return render_template("reportes/informe.html", secciones=secciones, anio=anio, mes=mes, cid=cid,
                           nombre_mes=MESES[mes - 1], totales=totales, periodos=periodos, meses=MESES,
                           contratos=Contrato.query.order_by(Contrato.codigo).all(),
                           nombres_alerta=NOMBRES_ALERTA, generado=_hora_chile())


def _hora_chile():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Santiago"))
    except Exception:
        return datetime.now()


# ---------------- Reporte al mandante ----------------
@bp.route("/mandante")
@login_required
def mandante_inicio():
    from flask import redirect, url_for
    ids = current_user.contratos_ids if current_user.es_mandante else [c.id for c in Contrato.query.all()]
    contratos = Contrato.query.filter(Contrato.id.in_(ids or [0])).order_by(Contrato.codigo).all()
    if len(contratos) == 1 and current_user.es_mandante:
        return redirect(url_for("reportes.reporte_mandante", cid=contratos[0].id))
    return render_template("reportes/mandante_inicio.html", contratos=contratos)

@bp.route("/contratos/<int:cid>/reporte-mandante")
@login_required
def reporte_mandante(cid):
    from .gestion import componentes, evaluar_componentes, curva_s, trazabilidad
    from .analisis import serie_reajustes, NOMBRES_ALERTA
    c = db.get_or_404(Contrato, cid)
    todos = c.estados_ordenados()
    if not todos:
        return render_template("reportes/mandante.html", c=c, eps=[], periodos=[])
    hasta = request.args.get("hasta") or f"{todos[-1].anio}-{todos[-1].mes:02d}"
    try:
        ha, hm = (int(x) for x in hasta.split("-"))
    except ValueError:
        ha, hm = todos[-1].anio, todos[-1].mes
    eps = [e for e in todos if (e.anio, e.mes) <= (ha, hm)] or todos[:1]
    ep = eps[-1]
    ind = indicadores_contrato(c, eps)
    comps = evaluar_componentes(componentes(c, eps), ind)
    reaj = serie_reajustes(eps)
    curva = curva_s(c, eps, ind)
    abiertas = ep.alertas.filter(Alerta.resuelta.is_(False), Alerta.severidad != "info").all()
    resueltas = ep.alertas.filter_by(resuelta=True).count()
    por_tipo = {}
    for a in abiertas:
        por_tipo.setdefault(NOMBRES_ALERTA.get(a.tipo, a.tipo), []).append(a)
    # Componentes con mayor movimiento en el período
    mov = sorted([x for x in comps if x["periodo"]], key=lambda x: -x["periodo"])
    return render_template(
        "reportes/mandante.html", c=c, eps=eps, ep=ep, ind=ind, comps=comps, reaj=reaj, por_tipo=por_tipo,
        resueltas=resueltas, mov=mov, eventos=trazabilidad(c, 15, hasta=(ha, hm)), hasta=f"{ha}-{hm:02d}",
        dot=_dotacion_hasta(c, eps), vista=_vista_mandante(),
        periodos=[(f"{e.anio}-{e.mes:02d}", e.periodo) for e in reversed(todos)], generado=_hora_chile(),
        grafico={"curva": curva, "plazo": ind["plazo"] if ind else None,
                 "comp": _grafico_componentes(comps, eps), "labels": [f"{MESES[e.mes - 1][:3]} {str(e.anio)[2:]}" for e in eps],
                 "periodo": [round(e.monto_periodo or 0) for e in eps],
                 "reaj_mes": [round(r["mes"] or 0) for r in reaj]})


def _dotacion_hasta(c, eps):
    from .gestion import dotacion
    return dotacion(c, eps)


def _vista_mandante():
    """Qué secciones ve un usuario mandante (lo define el administrador en Configuración)."""
    cfg = config_get("vista_mandante") or {}
    if not current_user.es_mandante:
        return {"obs": True, "traz": True, "controles": True}
    return {"obs": bool(cfg.get("obs", False)), "traz": bool(cfg.get("traz", True)), "controles": False}
