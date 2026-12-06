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
            "esperado": esperado or None, "proyeccion": proy, "vigente": round(vigente) if vigente else None,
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
