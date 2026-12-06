"""Indicadores de control de gestión de un contrato: componentes, curva S y trazabilidad."""
import json
import re
from collections import OrderedDict
from datetime import date

from .models import db, EstadoPago, HistorialEstado, Correccion, Alerta, MESES


def _clave(p):
    m = re.match(r"\s*(\d+)", str(p.item or ""))
    if m:
        return "g" + m.group(1)
    d = re.sub(r"\(.*?\)", "", (p.descripcion or "").lower())
    return "d:" + " ".join(d.split())[:60]


def _limpio(t):
    t = re.sub(r"\([^)]*\)?", "", t or "")
    return " ".join(t.split())


_GENERICAS = {"ingeniero", "ingeniera", "ingenieroa"}


def _nombre_auto(clave, partidas):
    descs = [_limpio(p.descripcion) for p in partidas if p.descripcion]
    if not descs:
        return clave
    if clave.startswith("d:"):
        return descs[0]
    nucleos = []
    for d in OrderedDict.fromkeys(descs):
        w = d.split()
        while len(w) > 1 and w[0].lower() in _GENERICAS | {"de", "del"}:
            w = w[1:]
        nucleos.append(w)
    primeras = [w[0].lower() for w in nucleos]
    cortos = []
    for w in nucleos:
        corto = w[0] if primeras.count(w[0].lower()) > 1 else " ".join(w[:3 if len(nucleos) == 1 else 2])
        corto = re.sub(r"\s+(y|de|del|la|el|en)$", "", corto, flags=re.I)
        corto = corto[:1].upper() + corto[1:]
        if corto.lower() not in [x.lower() for x in cortos]:
            cortos.append(corto)
    nombre = " / ".join(cortos)
    if len(nombre) > 48:
        nombre = nombre[:47].rsplit(" ", 1)[0] + "…"
    return f"{clave[1:]} · {nombre}"


def nombres_componentes(c):
    try:
        return json.loads(c.componentes_json) if c.componentes_json else {}
    except ValueError:
        return {}


def componentes(c, eps):
    """Lista de componentes con contratado, acumulado, avance y serie mensual del período."""
    if not eps:
        return []
    ult = eps[-1]
    nombres = nombres_componentes(c)
    grupos = OrderedDict()
    for p in ult.partidas.filter_by(tipo_fila="partida").order_by("orden").all():
        grupos.setdefault(_clave(p), []).append(p)
    serie = {k: [0.0] * len(eps) for k in grupos}
    for i, e in enumerate(eps):
        for p in e.partidas.filter_by(tipo_fila="partida").all():
            k = _clave(p)
            if k in serie:
                serie[k][i] += p.monto_periodo or 0
    res = []
    for k, ps in grupos.items():
        contratado = sum(p.monto_contrato or 0 for p in ps)
        acumulado = sum(p.monto_acumulado or 0 for p in ps)
        s = serie[k]
        ult3 = s[-3:]
        prom = sum(ult3) / len(ult3) if ult3 else 0
        res.append({"clave": k, "nombre": nombres.get(k) or _nombre_auto(k, ps), "auto": _nombre_auto(k, ps),
                    "n": len(ps), "codigos": ", ".join(p.item for p in ps if p.item)[:120],
                    "contratado": contratado, "acumulado": acumulado, "periodo": s[-1] if s else 0,
                    "anterior": s[-2] if len(s) > 1 else None,
                    "avance": acumulado / contratado * 100 if contratado else None,
                    "saldo": contratado - acumulado if contratado else None, "promedio": prom,
                    "meses_saldo": ((contratado - acumulado) / prom) if contratado and prom > 0 else None,
                    "serie": [round(x) for x in s]})
    res.sort(key=lambda x: -(x["contratado"] or x["acumulado"] or 0))
    return res


def evaluar_componentes(comps, ind):
    """Agrega una señal de decisión a cada componente según el plazo transcurrido."""
    plazo = ind.get("plazo") if ind else None
    meses_rest = ind.get("meses_restantes") if ind else None
    for x in comps:
        x["desvio"] = (x["avance"] - plazo) if x["avance"] is not None and plazo is not None else None
        if not x["contratado"] and x["acumulado"]:
            x["senal"] = ("info", "Sin monto contratado")
        elif x["avance"] is not None and x["avance"] > 100:
            x["senal"] = ("critica", "Sobre lo contratado")
        elif x["meses_saldo"] is not None and meses_rest is not None and x["meses_saldo"] < meses_rest - 1:
            x["senal"] = ("advertencia", "Saldo se agota antes del término")
        elif x["desvio"] is not None and x["desvio"] > 15:
            x["senal"] = ("advertencia", "Ritmo sobre el plazo")
        elif x["desvio"] is not None and x["desvio"] < -25 and x["contratado"]:
            x["senal"] = ("info", "Ritmo bajo el plazo")
        else:
            x["senal"] = ("ok", "En rango")
    return comps


def _sumar_mes(anio, mes, k):
    n = anio * 12 + mes - 1 + k
    return n // 12, n % 12 + 1


def curva_s(c, eps, ind):
    """Acumulado real vs. esperado lineal según el plazo, más proyección al ritmo actual."""
    if not eps or not ind:
        return None
    from .reportes import _fin_de_mes
    vigente = ind["vigente"]
    ini = (c.fecha_inicio.year, c.fecha_inicio.month) if c.fecha_inicio else (eps[0].anio, eps[0].mes)
    fin = (c.fecha_termino.year, c.fecha_termino.month) if c.fecha_termino else (eps[-1].anio, eps[-1].mes)
    if fin < (eps[-1].anio, eps[-1].mes):
        fin = (eps[-1].anio, eps[-1].mes)
    if ini > (eps[0].anio, eps[0].mes):
        ini = (eps[0].anio, eps[0].mes)
    meses = []
    a, m = ini
    while (a, m) <= fin and len(meses) < 240:
        meses.append((a, m))
        a, m = _sumar_mes(a, m, 1)
    real = {(e.anio, e.mes): e.monto_acumulado for e in eps}
    ids = {(e.anio, e.mes): e.id for e in eps}
    esperado = []
    programa = c.programa
    programado = None
    if programa:
        acum, programado = 0.0, []
        for a, m in meses:
            acum += programa.get(f"{a}-{m:02d}", 0)
            programado.append(round(acum))
    if c.fecha_inicio and c.fecha_termino and vigente:
        total = (c.fecha_termino - c.fecha_inicio).days
        for a, m in meses:
            f = min(max((_fin_de_mes(a, m) - c.fecha_inicio).days / total, 0), 1)
            esperado.append(round(vigente * f))
    ultimo = (eps[-1].anio, eps[-1].mes)
    proy = []
    k = 0
    for a, m in meses:
        if (a, m) < ultimo:
            proy.append(None)
        else:
            proy.append(round(eps[-1].monto_acumulado + ind["promedio"] * k))
            k += 1
    serie_real = [round(real[x]) if x in real else None for x in meses]
    return {"labels": [f"{MESES[m - 1][:3]} {str(a)[2:]}" for a, m in meses], "real": serie_real,
            "esperado": esperado or None, "programado": programado, "proyeccion": proy, "vigente": round(vigente) if vigente else None,
            "ids": [ids.get(x) for x in meses], "hoy": next((i for i, x in enumerate(meses) if x == ultimo), None)}


def trazabilidad(c, limite=60, hasta=None):
    """Eventos del contrato (más recientes primero): cargas, cambios de estado, correcciones y alertas resueltas."""
    eps = {e.id: e for e in c.estados.all()}
    if not eps:
        return []
    ids = list(eps)
    ev = []
    for e in eps.values():
        ev.append({"fecha": e.creado, "tipo": "carga", "icono": "bi-cloud-arrow-up", "ep": e,
                   "texto": f"EP N° {e.numero or '—'} de {e.periodo} cargado" + (f" por {e.subido_por.nombre}" if e.subido_por else "")})
    for h in HistorialEstado.query.filter(HistorialEstado.estado_pago_id.in_(ids)).all():
        e = eps[h.estado_pago_id]
        ev.append({"fecha": h.fecha, "tipo": "estado", "icono": "bi-arrow-right-circle", "ep": e,
                   "texto": f"{e.periodo}: {h.desde or '—'} → {h.hasta}" + (f" ({h.comentario})" if h.comentario else "")
                   + (f" · {h.usuario.nombre}" if h.usuario else "")})
    for k in Correccion.query.filter(Correccion.estado_pago_id.in_(ids)).all():
        e = eps[k.estado_pago_id]
        ev.append({"fecha": k.fecha, "tipo": "correccion", "icono": "bi-pencil-square", "ep": e,
                   "texto": f"{e.periodo}: corrección en {k.item or k.campo} ({k.valor_anterior or 'vacío'} → {k.valor_nuevo or 'vacío'})"
                   + (f" · {k.motivo}" if k.motivo else "") + (f" · {k.usuario.nombre}" if k.usuario else "")})
    n_res = (db.session.query(Alerta.estado_pago_id, db.func.count()).filter(Alerta.estado_pago_id.in_(ids), Alerta.resuelta.is_(True))
             .group_by(Alerta.estado_pago_id).all())
    for eid, n in n_res:
        e = eps[eid]
        ev.append({"fecha": None, "tipo": "alertas", "icono": "bi-check2-circle", "ep": e,
                   "texto": f"{e.periodo}: {n} alerta(s) revisada(s) y resuelta(s)"})
    if hasta:
        ev = [x for x in ev if (x["ep"].anio, x["ep"].mes) <= hasta]
    ev.sort(key=lambda x: (x["fecha"] or x["ep"].creado), reverse=True)
    return ev[:limite]


# ---------------- Programa de pagos (curva S planificada) ----------------
def meses_contrato(c, eps=None):
    eps = eps or []
    if c.fecha_inicio:
        ini = (c.fecha_inicio.year, c.fecha_inicio.month)
    elif eps:
        ini = (eps[0].anio, eps[0].mes)
    else:
        return []
    fin = (c.fecha_termino.year, c.fecha_termino.month) if c.fecha_termino else (eps[-1].anio, eps[-1].mes) if eps else ini
    meses, x = [], ini
    while x <= fin and len(meses) < 240:
        meses.append(x)
        x = _sumar_mes(x[0], x[1], 1)
    return meses


def _mes_de(v):
    from datetime import datetime as dt
    if isinstance(v, (dt, date)):
        return (v.year, v.month)
    if v is None:
        return None
    from .documentos_texto import detectar_periodos
    t = str(v).strip()
    m = re.fullmatch(r"(20\d\d)[-/](\d{1,2})", t)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    p = detectar_periodos(t)
    return sorted(p)[0] if len(p) == 1 else None


def leer_programa(datos):
    """Lee un Excel con columnas Mes + monto programado (del mes o acumulado). Devuelve {"AAAA-MM": monto_mes}."""
    import io
    from openpyxl import load_workbook
    from .excel_parser import a_numero, normalizar
    wb = load_workbook(io.BytesIO(datos), data_only=True, read_only=True)
    for ws in wb.worksheets:
        filas = list(ws.iter_rows(values_only=True, max_row=400))
        for i, fila in enumerate(filas[:30]):
            enc = [normalizar(v) for v in fila]
            c_mes = next((j for j, t in enumerate(enc) if t in ("mes", "periodo", "fecha") or t.startswith("mes ")), None)
            if c_mes is None:
                continue
            c_acum = next((j for j, t in enumerate(enc) if "acum" in t), None)
            c_monto = next((j for j, t in enumerate(enc) if j != c_mes and j != c_acum and
                            any(k in t for k in ("monto", "programado", "plan", "valor"))), None)
            if c_monto is None and c_acum is None:
                continue
            prog, previo = {}, 0.0
            for f in filas[i + 1:]:
                if c_mes >= len(f):
                    continue
                mes = _mes_de(f[c_mes])
                if not mes:
                    continue
                if c_monto is not None and c_monto < len(f) and a_numero(f[c_monto]) is not None:
                    val = a_numero(f[c_monto])
                elif c_acum is not None and c_acum < len(f) and a_numero(f[c_acum]) is not None:
                    acum = a_numero(f[c_acum])
                    val, previo = acum - previo, acum
                else:
                    continue
                prog[f"{mes[0]}-{mes[1]:02d}"] = prog.get(f"{mes[0]}-{mes[1]:02d}", 0) + val
            if prog:
                return dict(sorted(prog.items()))
    return {}


def plantilla_programa(c, eps):
    """Excel con un mes por fila (vigencia del contrato) para completar el programa de pagos."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Programa"
    ws.append(["Mes", "Monto programado del mes", "Acumulado programado"])
    for cel in ws[1]:
        cel.font, cel.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
    prog = c.programa
    for n, (a, m) in enumerate(meses_contrato(c, eps), start=2):
        ws.append([date(a, m, 1), prog.get(f"{a}-{m:02d}"), f"=SUM($B$2:B{n})"])
        ws.cell(row=n, column=1).number_format = "mmm-yyyy"
        ws.cell(row=n, column=2).number_format = ws.cell(row=n, column=3).number_format = "#,##0"
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 14, 28, 24
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def programado_acumulado(c, anio, mes):
    prog = c.programa
    if not prog:
        return None
    return sum(v for k, v in prog.items() if k <= f"{anio}-{mes:02d}")


# ---------------- Dotación ----------------
_UNIDADES_PERSONA = {"mes", "meses", "mes persona", "persona mes", "pers mes", "hm", "h m", "mes hombre", "hombre mes"}
_NO_PERSONAS = re.compile(r"camioneta|veh[ií]culo|arriendo|gasto|equipo|insumo|materiales|licencia|software", re.I)


def _es_persona(p):
    from .excel_parser import normalizar
    return normalizar(p.unidad) in _UNIDADES_PERSONA and not _NO_PERSONAS.search(p.descripcion or "")


def dotacion(c, eps):
    """Personas-mes por componente (cantidad del período de partidas en unidad 'mes' de cargos) y costo por persona."""
    if not eps:
        return None
    nombres = {x["clave"]: x["nombre"] for x in componentes(c, eps)}
    por_comp, total, cargos = OrderedDict(), [0.0] * len(eps), {}
    montos = {}
    for i, e in enumerate(eps):
        for p in e.partidas.filter_by(tipo_fila="partida").all():
            if not _es_persona(p) or not p.cant_periodo:
                continue
            k = _clave(p)
            por_comp.setdefault(k, [0.0] * len(eps))[i] += p.cant_periodo
            montos.setdefault(k, [0.0] * len(eps))[i] += p.monto_periodo or 0
            total[i] += p.cant_periodo
            if i == len(eps) - 1:
                cargo = _limpio(p.descripcion)
                cargos[cargo] = cargos.get(cargo, 0) + p.cant_periodo
    if not any(total):
        return None
    filas = []
    for k, serie in por_comp.items():
        actual, previo = serie[-1], (serie[-2] if len(serie) > 1 else None)
        filas.append({"clave": k, "nombre": nombres.get(k, k), "serie": [round(x, 2) for x in serie], "actual": actual,
                      "anterior": previo, "variacion": (actual - previo) if previo is not None else None,
                      "costo_persona": montos[k][-1] / actual if actual else None, "monto": montos[k][-1]})
    filas.sort(key=lambda x: -x["actual"])
    return {"filas": filas, "total": [round(x, 2) for x in total], "actual": total[-1],
            "anterior": total[-2] if len(total) > 1 else None,
            "cargos": sorted(cargos.items(), key=lambda x: -x[1])[:15]}
