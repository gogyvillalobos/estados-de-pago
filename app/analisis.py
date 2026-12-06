"""Validaciones de cada estado de pago y cuadratura de acumulados entre meses."""
from .models import db, Alerta, EstadoPago, Partida, MESES
from .excel_parser import ETIQUETAS_TXT
from .utils import fmt_money, fmt_num

IVA = 0.19

NOMBRES_ALERTA = {
    "fila_no_cuadra": "Fila no cuadra (ant.+período≠acum.)",
    "cantidad_no_cuadra": "Cantidades no cuadran",
    "cantidad_por_precio": "Cantidad × precio ≠ monto",
    "periodo_negativo": "Monto del período negativo",
    "sobre_ejecucion": "Partida sobre 100%",
    "sin_monto_contrato": "Avance sin monto contratado",
    "total_no_cuadra": "Suma ≠ fila de total",
    "caratula_no_cuadra": "Carátula no cuadra",
    "sobre_contrato": "Acumulado sobre el contrato",
    "dato_inconsistente": "Dato inconsistente",
    "periodo_inconsistente": "Período inconsistente",
    "meses_faltantes": "Meses sin EP",
    "numeracion": "Numeración no correlativa",
    "partida_nueva": "Partida nueva",
    "acumulado_no_calza": "Acumulado no calza con mes anterior",
    "cantidad_no_calza": "Cantidad no calza con mes anterior",
    "precio_modificado": "Precio unitario modificado",
    "contrato_modificado": "Contrato modificado",
    "partida_eliminada": "Partida eliminada",
    "acumulado_total_no_calza": "Total acumulado no calza",
    "caratula_no_calza": "Carátula no calza con mes anterior",
    "reajuste_no_calza": "Reajuste acumulado no calza",
    "sin_ep_anterior": "Sin EP anterior cargado",
    "documentacion_incompleta": "Documentación incompleta",
    "ritmo_contrato": "Saldo se agota antes del término",
    "fisico_vs_financiero": "Avance físico ≠ financiero",
    "cobro_sin_avance": "Cobro sin avance físico",
    "cantidad_sobre_contrato": "Cantidad sobre lo contratado",
    "f30_periodo": "F30 de otro período",
    "boleta_vencida": "Boleta de garantía vencida",
    "boleta_por_vencer": "Boleta de garantía por vencer",
    "boleta_no_cubre": "Boleta no cubre el plazo",
    "reajuste_porcentaje": "Reajuste ≠ % × base",
    "reajuste_cambio": "Cambio en el % de reajuste",
}

DIAS_AVISO_BOLETA = 30

# Diferencia mínima entre % físico y % financiero para alertar (puntos porcentuales)
UMBRAL_FISICO_PP = 5.0


def _tol(valor, pesos=1.0, rel=0.0):
    return max(pesos, abs(valor or 0) * rel)


def _difiere(a, b, pesos=1.0, rel=0.0):
    if a is None or b is None:
        return False
    return abs(a - b) > _tol(max(abs(a), abs(b)), pesos, rel)


def _etiqueta(p):
    partes = [x for x in (p.item, (p.descripcion or "")[:60]) if x]
    return " · ".join(partes) or f"fila {p.fila_excel}"


class _Acumulador:
    def __init__(self, ep):
        self.ep = ep
        self.alertas = []

    def add(self, severidad, tipo, mensaje, item=None, esperado=None, encontrado=None):
        self.alertas.append(Alerta(estado_pago_id=self.ep.id, severidad=severidad, tipo=tipo,
                                   mensaje=mensaje, item=item, valor_esperado=esperado,
                                   valor_encontrado=encontrado))


def analizar(ep: EstadoPago):
    """Recalcula totales y alertas del estado de pago. Conserva lo marcado como resuelto."""
    previas = {(a.tipo, a.item or "", a.mensaje): a for a in ep.alertas.all()}
    for a in ep.alertas.all():
        db.session.delete(a)
    db.session.flush()

    partidas = [p for p in ep.partidas.all() if p.tipo_fila == "partida"]
    resumen_filas = [p for p in ep.partidas.all() if p.tipo_fila == "resumen"]
    ep.monto_contrato = sum(p.monto_contrato or 0 for p in partidas)
    ep.monto_anterior = sum(p.monto_anterior or 0 for p in partidas)
    ep.monto_periodo = sum(p.monto_periodo or 0 for p in partidas)
    ep.monto_acumulado = sum(p.monto_acumulado or 0 for p in partidas)

    acc = _Acumulador(ep)
    _validar_filas(acc, partidas)
    _validar_fisico(acc, partidas)
    _validar_totales(acc, ep)
    _validar_caratula(acc, ep, resumen_filas)
    _validar_meta(acc, ep)
    _validar_documentos(acc, ep)
    _validar_boleta(acc, ep)
    _validar_ritmo(acc, ep)
    _validar_reajuste(acc, ep)
    anterior = ep.anterior()
    if anterior:
        _comparar_con_anterior(acc, ep, anterior)
    elif ep.monto_anterior and abs(ep.monto_anterior) > 1:
        acc.add("info", "sin_ep_anterior",
                f"El EP informa un acumulado anterior de {fmt_money(ep.monto_anterior)}, pero no hay un "
                f"estado de pago anterior cargado en la plataforma para verificarlo.")

    for a in acc.alertas:
        prev = previas.get((a.tipo, a.item or "", a.mensaje))
        if prev and prev.resuelta:
            a.resuelta, a.resuelta_por_id, a.comentario = True, prev.resuelta_por_id, prev.comentario
        db.session.add(a)
    db.session.flush()
    return acc.alertas


def _validar_filas(acc, partidas):
    sin_contrato = []
    for p in partidas:
        et = _etiqueta(p)
        if p.monto_anterior is not None and p.monto_periodo is not None and p.monto_acumulado is not None:
            esperado = p.monto_anterior + p.monto_periodo
            if _difiere(esperado, p.monto_acumulado, 2):
                acc.add("critica", "fila_no_cuadra",
                        f"{et}: anterior + período ({fmt_money(esperado)}) no coincide con el acumulado "
                        f"informado ({fmt_money(p.monto_acumulado)}).", p.item, esperado, p.monto_acumulado)
        if p.cant_anterior is not None and p.cant_periodo is not None and p.cant_acumulada is not None:
            esperado = p.cant_anterior + p.cant_periodo
            if _difiere(esperado, p.cant_acumulada, 0.001):
                acc.add("advertencia", "cantidad_no_cuadra",
                        f"{et}: cantidad anterior + período ({fmt_num(esperado, 3)}) no coincide con la "
                        f"cantidad acumulada ({fmt_num(p.cant_acumulada, 3)}).", p.item, esperado, p.cant_acumulada)
        if p.cant_periodo and p.precio_unitario and p.monto_periodo is not None:
            esperado = p.cant_periodo * p.precio_unitario
            if _difiere(esperado, p.monto_periodo, 2, 0.0005):
                acc.add("advertencia", "cantidad_por_precio",
                        f"{et}: cantidad del período × precio unitario = {fmt_money(esperado)}, pero el monto "
                        f"del período es {fmt_money(p.monto_periodo)}.", p.item, esperado, p.monto_periodo)
        if p.monto_periodo is not None and p.monto_periodo < -1:
            acc.add("advertencia", "periodo_negativo",
                    f"{et}: monto del período negativo ({fmt_money(p.monto_periodo)}). Verifica si corresponde "
                    f"a un descuento o corrección.", p.item, None, p.monto_periodo)
        if p.monto_contrato and p.monto_acumulado and p.monto_acumulado > p.monto_contrato + 1:
            pct = p.monto_acumulado / p.monto_contrato * 100
            acc.add("advertencia", "sobre_ejecucion",
                    f"{et}: acumulado {fmt_money(p.monto_acumulado)} supera el monto contratado de la partida "
                    f"({fmt_money(p.monto_contrato)}), avance {fmt_num(pct, 1)}%.", p.item,
                    p.monto_contrato, p.monto_acumulado)
        elif not p.monto_contrato and p.monto_acumulado and abs(p.monto_acumulado) > 1:
            sin_contrato.append(p)
    if sin_contrato:
        total = sum(p.monto_acumulado for p in sin_contrato)
        items = ", ".join(p.item or (p.descripcion or "")[:25] for p in sin_contrato[:12])
        acc.add("info", "sin_monto_contrato",
                f"{len(sin_contrato)} partidas tienen avance ({fmt_money(total)} acumulado) pero monto contratado "
                f"en cero: {items}{'…' if len(sin_contrato) > 12 else ''}.", None, 0, total)


def fisico_financiero(partidas):
    """Compara por partida el avance físico (cantidades) con el financiero (montos)."""
    filas = []
    for p in partidas:
        if p.tipo_fila != "partida":
            continue
        pf = (p.cant_acumulada / p.cant_contrato * 100) if p.cant_contrato and p.cant_acumulada is not None else None
        pm = (p.monto_acumulado / p.monto_contrato * 100) if p.monto_contrato and p.monto_acumulado is not None else None
        valorizado = (p.cant_acumulada * p.precio_unitario) if p.cant_acumulada is not None and p.precio_unitario else None
        dif_monto = (p.monto_acumulado - valorizado) if valorizado is not None and p.monto_acumulado is not None else None
        if pf is None and pm is None:
            continue
        filas.append({"p": p, "pct_fisico": pf, "pct_financiero": pm,
                      "brecha": (pm - pf) if pf is not None and pm is not None else None,
                      "valorizado": valorizado, "dif_monto": dif_monto,
                      "cobro_sin_avance": bool(p.cant_periodo is not None and abs(p.cant_periodo) < 1e-9
                                               and (p.monto_periodo or 0) > 1 and p.cant_contrato)})
    return filas


def _validar_fisico(acc, partidas):
    for f in fisico_financiero(partidas):
        p, et = f["p"], _etiqueta(f["p"])
        if f["cobro_sin_avance"]:
            acc.add("advertencia", "cobro_sin_avance",
                    f"{et}: se cobran {fmt_money(p.monto_periodo)} en el período pero la cantidad del período es 0.",
                    p.item, 0, p.monto_periodo)
        if p.cant_contrato and p.cant_acumulada and p.cant_acumulada > p.cant_contrato * 1.0001 + 1e-6:
            acc.add("advertencia", "cantidad_sobre_contrato",
                    f"{et}: cantidad acumulada {fmt_num(p.cant_acumulada, 3)} {p.unidad or ''} supera la contratada "
                    f"({fmt_num(p.cant_contrato, 3)}).", p.item, p.cant_contrato, p.cant_acumulada)
        b = f["brecha"]
        if b is not None and abs(b) >= UMBRAL_FISICO_PP and abs(f["dif_monto"] or 0) > 1000:
            lado = "financiero sobre el físico (se cobra más de lo ejecutado)" if b > 0 else "físico sobre el financiero"
            acc.add("advertencia" if b > 0 else "info", "fisico_vs_financiero",
                    f"{et}: avance físico {fmt_num(f['pct_fisico'], 1)}% vs financiero {fmt_num(f['pct_financiero'], 1)}% "
                    f"({lado}). Cantidad acumulada × P.U. = {fmt_money(f['valorizado'])}, monto acumulado "
                    f"{fmt_money(p.monto_acumulado)}.", p.item, f["valorizado"], p.monto_acumulado)


def reajuste_ep(ep):
    """Datos del reajuste de un EP: % aplicado (de 'Reajuste (2,738%)'), base, monto del mes y acumulado."""
    import re
    filas = ep.partidas.filter_by(tipo_fila="resumen").order_by(Partida.orden).all() if ep.id else []
    r = ep.resumen or {}
    fila = next((p for p in filas if "reajuste" in (p.descripcion or "").lower()), None)
    pct = None
    if fila:
        m = re.search(r"(-?\d+(?:[.,]\d+)?)\s*%", fila.descripcion or "")
        if m:
            pct = float(m.group(1).replace(",", "."))
    # Base: el total neto inmediatamente anterior a la fila de reajuste; si no, el valor del EP sin reajuste
    base = None
    if fila:
        previas = [p for p in filas if (p.orden or 0) < (fila.orden or 0) and p.monto_periodo
                   and "neto" in (p.descripcion or "").lower()]
        if previas:
            base = previas[-1].monto_periodo
    base = base or r.get("valor_presente_ep") or ep.monto_periodo
    mes = r.get("reajuste_ep")
    if mes is None and fila:
        mes = fila.monto_periodo
    acum = r.get("reajustes_acumulados")
    if acum is None and fila:
        acum = fila.monto_acumulado
    if mes is None and acum is None and pct is None:
        return None
    calculado = round(base * pct / 100) if base and pct is not None else None
    return {"pct": pct, "base": base, "mes": mes, "acumulado": acum, "calculado": calculado,
            "diferencia": (mes - calculado) if mes is not None and calculado is not None else None}


def _validar_reajuste(acc, ep):
    d = reajuste_ep(ep)
    if not d:
        return
    if d["diferencia"] is not None and abs(d["diferencia"]) > max(2, abs(d["mes"] or 0) * 0.001):
        acc.add("advertencia", "reajuste_porcentaje",
                f"Reajuste del período {fmt_money(d['mes'])}, pero {fmt_num(d['pct'], 3)}% × base "
                f"{fmt_money(d['base'])} = {fmt_money(d['calculado'])} (diferencia {fmt_money(d['diferencia'])}).",
                None, d["calculado"], d["mes"])
    ant = ep.anterior()
    da = reajuste_ep(ant) if ant else None
    if da and da["pct"] is not None and d["pct"] is not None and abs(da["pct"] - d["pct"]) > 1e-6:
        acc.add("info", "reajuste_cambio",
                f"El % de reajuste cambió de {fmt_num(da['pct'], 3)}% ({ant.periodo}) a {fmt_num(d['pct'], 3)}%. "
                f"Verifica que corresponda a la variación del índice pactado.", None, da["pct"], d["pct"])


def serie_reajustes(eps):
    """Serie mensual y acumulada de reajustes netos de una lista de EP ordenados."""
    filas, suma = [], 0
    for e in eps:
        d = reajuste_ep(e) or {}
        mes = d.get("mes") or 0
        suma += mes
        filas.append({"ep": e, "pct": d.get("pct"), "base": d.get("base"), "mes": mes,
                      "calculado": d.get("calculado"), "diferencia": d.get("diferencia"),
                      "acumulado": d["acumulado"] if d.get("acumulado") is not None else suma})
    return filas


def _validar_totales(acc, ep):
    meta = ep.meta
    total = meta.get("total_excel") or {}
    if not total:
        return
    nombres = {"monto_contrato": ("monto contratado", ep.monto_contrato),
               "monto_anterior": ("acumulado anterior", ep.monto_anterior),
               "monto_periodo": ("monto del período", ep.monto_periodo),
               "monto_acumulado": ("acumulado a la fecha", ep.monto_acumulado)}
    for campo, (nombre, suma) in nombres.items():
        informado = total.get(campo)
        if informado is None or not _difiere(suma, informado, 1):
            continue
        sev = "critica" if abs(suma - informado) > max(1000, abs(informado) * 0.0001) else "advertencia"
        acc.add(sev, "total_no_cuadra",
                f"La suma de las partidas en {nombre} es {fmt_money(suma)}, pero la fila "
                f"\"{total.get('descripcion') or 'TOTAL'}\" del Excel indica {fmt_money(informado)} "
                f"(diferencia {fmt_money(suma - informado)}).", None, informado, suma)


def _buscar_resumen(filas, *palabras):
    for p in filas:
        d = (p.descripcion or "").lower()
        if all(w in d for w in palabras):
            return p
    return None


def _validar_caratula(acc, ep, resumen_filas):
    r = ep.resumen
    if not r:
        return

    def chk(clave, valor_calc, desc_calc, sev="critica", pesos=1.0):
        inf = r.get(clave)
        if inf is None or valor_calc is None or not _difiere(inf, valor_calc, pesos):
            return
        acc.add(sev, "caratula_no_cuadra",
                f"Carátula: \"{ETIQUETAS_TXT[clave]}\" = {fmt_money(inf)}, pero {desc_calc} = "
                f"{fmt_money(valor_calc)} (diferencia {fmt_money(inf - valor_calc)}).", None, valor_calc, inf)

    chk("cobrado_a_la_fecha", ep.monto_acumulado, "el acumulado a la fecha del detalle")
    chk("pagado_ep_anterior", ep.monto_anterior, "el acumulado anterior del detalle")
    chk("valor_presente_ep", ep.monto_periodo, "el monto del período del detalle")
    if r.get("pagado_ep_anterior") is not None and r.get("valor_presente_ep") is not None:
        chk("cobrado_a_la_fecha", r["pagado_ep_anterior"] + r["valor_presente_ep"],
            "pagado al EP anterior + valor del presente EP")
    if r.get("valor_presente_ep") is not None and r.get("reajuste_ep") is not None:
        chk("valor_presente_con_reajuste", r["valor_presente_ep"] + r["reajuste_ep"],
            "valor presente + reajuste")
    base = r.get("valor_presente_con_reajuste")
    if base is not None:
        chk("total_neto", base - (r.get("descuento_kpi") or 0), "valor con reajuste − descuentos")
    if r.get("total_neto") is not None:
        chk("iva", round(r["total_neto"] * IVA, 2), "el 19% del total neto", "advertencia", 2)
        if r.get("iva") is not None:
            chk("total_facturar", r["total_neto"] + r["iva"], "total neto + IVA")
    if r.get("valor_contrato_inicial") is not None:
        vigente_calc = r["valor_contrato_inicial"] + (r.get("aumentos_disminuciones") or 0)
        chk("valor_contrato_vigente", vigente_calc, "valor inicial + aumentos/disminuciones")
    if r.get("valor_contrato_vigente") and ep.monto_acumulado > r["valor_contrato_vigente"] + 1:
        acc.add("critica", "sobre_contrato",
                f"El acumulado a la fecha ({fmt_money(ep.monto_acumulado)}) supera el valor vigente del "
                f"contrato ({fmt_money(r['valor_contrato_vigente'])}).", None,
                r["valor_contrato_vigente"], ep.monto_acumulado)

    # Detalle (filas bajo el total) vs carátula
    neto = _buscar_resumen(resumen_filas, "valor neto")
    if neto and neto.monto_periodo is not None:
        chk("total_neto", neto.monto_periodo, "\"VALOR NETO ESTADO DE PAGO\" de la hoja de detalle")
    reaj = _buscar_resumen(resumen_filas, "reajuste")
    if reaj:
        if reaj.monto_periodo is not None:
            chk("reajuste_ep", reaj.monto_periodo, "el reajuste del período en la hoja de detalle")
        if reaj.monto_acumulado is not None:
            chk("reajustes_acumulados", reaj.monto_acumulado, "el reajuste acumulado en la hoja de detalle")
    pagar = _buscar_resumen(resumen_filas, "total a pagar")
    if pagar and pagar.monto_periodo is not None:
        chk("total_facturar", pagar.monto_periodo, "\"TOTAL A PAGAR\" de la hoja de detalle", "critica", 2)


def _validar_ritmo(acc, ep):
    from .reportes import indicadores_contrato
    c = ep.contrato
    if not c or not c.fecha_termino:
        return
    eps = [e for e in c.estados_ordenados() if e.clave_periodo <= ep.clave_periodo]
    if len(eps) < 3:
        return
    ind = indicadores_contrato(c, eps)
    if not ind or not ind["agota"]:
        return
    anio, mes, meses = ind["agota"]
    if (anio, mes) < (c.fecha_termino.year, c.fecha_termino.month):
        acc.add("advertencia", "ritmo_contrato",
                f"Al ritmo de los últimos EP ({fmt_money(ind['promedio'])}/mes) el saldo del contrato "
                f"({fmt_money(ind['saldo'])}) alcanza hasta {MESES[mes - 1]} {anio}, antes del término "
                f"({c.fecha_termino.strftime('%d-%m-%Y')}).", None, ind["vigente"], ind["proyeccion"])


def _validar_documentos(acc, ep):
    from .models import CATEGORIAS_DOC
    docs = ep.documentos.all()
    if not docs:
        return  # EP cargado sin zip: no se controla la documentación
    presentes = {d.categoria for d in docs}
    faltan = [nombre for clave, nombre, requerido, _ in CATEGORIAS_DOC if requerido and clave not in presentes]
    if faltan:
        acc.add("advertencia", "documentacion_incompleta",
                f"Documentación incompleta en el zip del EP: falta {', '.join(faltan)}.")
    _validar_f30(acc, ep, docs)


def _validar_f30(acc, ep, docs):
    """El F30 / F30-1 debe corresponder al mes del EP o al mes anterior (remuneraciones del mes previo)."""
    from .documentos_texto import detectar_periodos
    k = ep.anio * 12 + ep.mes - 1
    validos = {(k // 12, k % 12 + 1), ((k - 1) // 12, (k - 1) % 12 + 1)}
    for d in docs:
        if d.categoria not in ("f30", "f30_1") or not d.texto:
            continue
        periodos = detectar_periodos(d.texto)
        if periodos and not (periodos & validos):
            txt = ", ".join(f"{MESES[m - 1]} {a}" for a, m in sorted(periodos)[:4])
            acc.add("advertencia", "f30_periodo",
                    f"{d.nombre}: el certificado menciona {txt}, que no corresponde a {ep.periodo} "
                    f"ni al mes anterior.", d.nombre[:100])


def _validar_boleta(acc, ep):
    c = ep.contrato
    if not c.boleta_vencimiento or ep.siguiente():
        return  # se controla solo en el último EP del contrato
    dias = c.dias_boleta
    v = c.boleta_vencimiento.strftime("%d-%m-%Y")
    if dias < 0:
        acc.add("critica", "boleta_vencida", f"La boleta de garantía{' N° ' + c.boleta_numero if c.boleta_numero else ''} "
                f"venció el {v} (hace {-dias} días).")
    elif dias <= DIAS_AVISO_BOLETA:
        acc.add("advertencia", "boleta_por_vencer", f"La boleta de garantía{' N° ' + c.boleta_numero if c.boleta_numero else ''} "
                f"vence el {v} (en {dias} días).")
    if c.fecha_termino and c.boleta_vencimiento < c.fecha_termino:
        acc.add("advertencia", "boleta_no_cubre", f"La boleta de garantía vence el {v}, antes del término del contrato "
                f"({c.fecha_termino:%d-%m-%Y}).")


def _validar_meta(acc, ep):
    m = ep.meta
    contrato = ep.contrato
    num_det = str(m.get("contrato") or "").strip()
    num_car = str(m.get("contrato_caratula") or "").strip()
    if num_det and num_car and num_det != num_car:
        acc.add("advertencia", "dato_inconsistente",
                f"El N° de contrato de la carátula ({num_car}) no coincide con el de la hoja de detalle "
                f"({num_det}).")
    if num_det and contrato and contrato.codigo and num_det != contrato.codigo.strip():
        acc.add("advertencia", "dato_inconsistente",
                f"El archivo indica el contrato {num_det}, pero se cargó en el contrato {contrato.codigo}.")
    if m.get("mes") and m.get("anio") and (m["mes"], m["anio"]) != (ep.mes, ep.anio):
        acc.add("advertencia", "periodo_inconsistente",
                f"El archivo indica el período {MESES[m['mes'] - 1]} {m['anio']}, pero se cargó como {ep.periodo}.")
    if m.get("numero") and ep.numero and int(m["numero"]) != ep.numero:
        acc.add("advertencia", "dato_inconsistente",
                f"El archivo indica EP N° {m['numero']}, pero se registró como EP N° {ep.numero}.")


def _comparar_con_anterior(acc, ep, ant):
    meses = ep.clave_periodo - ant.clave_periodo
    if meses > 1:
        acc.add("advertencia", "meses_faltantes",
                f"Faltan {meses - 1} mes(es) entre el EP anterior cargado ({ant.periodo}) y este ({ep.periodo}).")
    if ep.numero and ant.numero and ep.numero != ant.numero + 1:
        acc.add("advertencia", "numeracion",
                f"Numeración no correlativa: el EP anterior es N° {ant.numero} y este es N° {ep.numero}.")

    def comparable(p):
        # Las filas de total ya se comparan en "acumulado total"; se comparan partidas y ajustes (reajuste, etc.)
        return p.tipo_fila == "partida" or (p.tipo_fila == "resumen" and "total" not in (p.descripcion or "").lower())
    actuales = {p.clave: p for p in ep.partidas.all() if comparable(p)}
    previas = {p.clave: p for p in ant.partidas.all() if comparable(p)}

    for clave, p in actuales.items():
        q = previas.get(clave)
        et = _etiqueta(p)
        if q is None:
            if p.tipo_fila == "partida":
                acc.add("info", "partida_nueva", f"{et}: partida nueva respecto del EP {ant.periodo}.", p.item)
            continue
        # Acumulado del mes anterior debe ser igual al "anterior" de este mes
        if q.monto_acumulado is not None:
            ant_actual = p.monto_anterior
            if ant_actual is None and p.monto_acumulado is not None and p.monto_periodo is not None:
                ant_actual = p.monto_acumulado - p.monto_periodo
            if _difiere(q.monto_acumulado, ant_actual, 1):
                acc.add("critica", "acumulado_no_calza",
                        f"{et}: el acumulado de {ant.periodo} fue {fmt_money(q.monto_acumulado)}, pero en "
                        f"{ep.periodo} el acumulado anterior es {fmt_money(ant_actual)} "
                        f"(diferencia {fmt_money(ant_actual - q.monto_acumulado)}).",
                        p.item, q.monto_acumulado, ant_actual)
        if p.tipo_fila != "partida":
            continue
        if q.cant_acumulada is not None and p.cant_anterior is not None and \
                _difiere(q.cant_acumulada, p.cant_anterior, 0.001):
            acc.add("advertencia", "cantidad_no_calza",
                    f"{et}: la cantidad acumulada de {ant.periodo} fue {fmt_num(q.cant_acumulada, 3)}, pero en "
                    f"{ep.periodo} la cantidad anterior es {fmt_num(p.cant_anterior, 3)}.",
                    p.item, q.cant_acumulada, p.cant_anterior)
        if _difiere(q.precio_unitario, p.precio_unitario, 0.5):
            acc.add("advertencia", "precio_modificado",
                    f"{et}: el precio unitario cambió de {fmt_money(q.precio_unitario)} a "
                    f"{fmt_money(p.precio_unitario)}.", p.item, q.precio_unitario, p.precio_unitario)
        elif _difiere(q.monto_contrato, p.monto_contrato, 1):
            acc.add("info", "contrato_modificado",
                    f"{et}: el monto contratado cambió de {fmt_money(q.monto_contrato)} a "
                    f"{fmt_money(p.monto_contrato)}.", p.item, q.monto_contrato, p.monto_contrato)

    for clave, q in previas.items():
        if clave not in actuales and q.tipo_fila == "partida" and q.monto_acumulado and abs(q.monto_acumulado) > 1:
            acc.add("critica", "partida_eliminada",
                    f"{_etiqueta(q)}: tenía {fmt_money(q.monto_acumulado)} acumulado en {ant.periodo} y no "
                    f"aparece en {ep.periodo}.", q.item, q.monto_acumulado, None)

    if _difiere(ant.monto_acumulado, ep.monto_anterior, 1):
        acc.add("critica", "acumulado_total_no_calza",
                f"Acumulado total: {ant.periodo} cerró con {fmt_money(ant.monto_acumulado)}, pero {ep.periodo} "
                f"parte con un acumulado anterior de {fmt_money(ep.monto_anterior)} "
                f"(diferencia {fmt_money(ep.monto_anterior - ant.monto_acumulado)}).",
                None, ant.monto_acumulado, ep.monto_anterior)

    ra, rp = ep.resumen, ant.resumen
    if rp.get("cobrado_a_la_fecha") is not None and ra.get("pagado_ep_anterior") is not None and \
            _difiere(rp["cobrado_a_la_fecha"], ra["pagado_ep_anterior"], 1):
        acc.add("critica", "caratula_no_calza",
                f"Carátula: {ant.periodo} informó {fmt_money(rp['cobrado_a_la_fecha'])} cobrado a la fecha, pero "
                f"{ep.periodo} indica {fmt_money(ra['pagado_ep_anterior'])} pagado al EP anterior "
                f"(diferencia {fmt_money(ra['pagado_ep_anterior'] - rp['cobrado_a_la_fecha'])}).",
                None, rp["cobrado_a_la_fecha"], ra["pagado_ep_anterior"])
    if rp.get("reajustes_acumulados") is not None and ra.get("reajuste_ep") is not None and \
            ra.get("reajustes_acumulados") is not None:
        esperado = rp["reajustes_acumulados"] + ra["reajuste_ep"]
        if _difiere(esperado, ra["reajustes_acumulados"], 1):
            acc.add("critica", "reajuste_no_calza",
                    f"Reajustes acumulados: {ant.periodo} ({fmt_money(rp['reajustes_acumulados'])}) + reajuste de "
                    f"este EP ({fmt_money(ra['reajuste_ep'])}) = {fmt_money(esperado)}, pero la carátula indica "
                    f"{fmt_money(ra['reajustes_acumulados'])}.", None, esperado, ra["reajustes_acumulados"])
    if _difiere(rp.get("valor_contrato_vigente"), ra.get("valor_contrato_vigente"), 1):
        acc.add("info", "contrato_modificado",
                f"El valor vigente del contrato cambió de {fmt_money(rp['valor_contrato_vigente'])} a "
                f"{fmt_money(ra['valor_contrato_vigente'])}.", None,
                rp["valor_contrato_vigente"], ra["valor_contrato_vigente"])


def reanalizar_contrato(contrato):
    for ep in contrato.estados_ordenados():
        analizar(ep)
