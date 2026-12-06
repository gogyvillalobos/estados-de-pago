"""Lectura flexible de estados de pago en Excel.

No exige un formato fijo: busca automáticamente la fila de encabezados, reconoce las
columnas por sus nombres habituales (Ítem, Descripción, Unidad, Cantidad, P.U., Total,
Anterior, Actual / Presente, Acumulado, % Avance, etc.), incluidos los encabezados de dos
niveles (p. ej. "CANTIDADES > Anterior" y "MONTOS > Anterior"). El usuario puede corregir el
mapeo en pantalla, y la plataforma recuerda el último mapeo de cada contrato.
"""
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, date

from openpyxl import load_workbook

CAMPOS = [
    ("item", "Ítem / Código"),
    ("descripcion", "Descripción / Partida"),
    ("unidad", "Unidad"),
    ("cant_contrato", "Cantidad contrato"),
    ("precio_unitario", "Precio unitario"),
    ("monto_contrato", "Monto contrato (total partida)"),
    ("cant_anterior", "Cantidad anterior"),
    ("cant_periodo", "Cantidad del período"),
    ("cant_acumulada", "Cantidad acumulada"),
    ("monto_anterior", "Monto anterior"),
    ("monto_periodo", "Monto del período"),
    ("monto_acumulado", "Monto acumulado"),
    ("porcentaje_avance", "% Avance"),
]
CAMPOS_TEXTO = {"item", "descripcion", "unidad"}
CAMPOS_NUM = [c for c, _ in CAMPOS if c not in CAMPOS_TEXTO]
CAMPOS_MONTO = ["monto_contrato", "monto_anterior", "monto_periodo", "monto_acumulado"]

MESES_TXT = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
             "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11,
             "diciembre": 12}


def normalizar(texto):
    if texto is None:
        return ""
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    t = t.lower().replace("$", " pesos ").replace("%", " porc ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def _tiene(t, *palabras):
    tokens = t.split()
    for p in palabras:
        if " " in p:
            if p in t:
                return True
        elif p in tokens:
            return True
    return False


def _periodo_de(t):
    if _tiene(t, "anterior", "anteriores", "ant", "previo", "eepp anteriores", "ep anterior"):
        return "anterior"
    if _tiene(t, "acumulado", "acumulada", "acumulados", "acumuladas", "acum", "a la fecha", "total acumulado"):
        return "acumulado"
    if _tiene(t, "actual", "presente", "periodo", "mes", "este ep", "este estado", "del mes", "ep actual"):
        return "periodo"
    if _tiene(t, "contrato", "contratado", "contratada", "presupuesto", "original", "oferta", "ppto"):
        return "contrato"
    return None


def _tipo_de(t):
    if _tiene(t, "pu", "p u", "precio", "precio unitario", "unitario", "precio unit", "valor unitario"):
        return "pu"
    if _tiene(t, "porc", "porcentaje", "porcentual") or (
            _tiene(t, "avance") and not _tiene(t, "fisico", "financiero", "monto", "montos", "cantidad")):
        return "porc"
    if _tiene(t, "cant", "cantidad", "cantidades", "cub", "cubicacion", "metrado", "qty", "fisico", "fisica"):
        return "cant"
    if _tiene(t, "monto", "montos", "valor", "valores", "pesos", "total", "importe", "costo", "clp", "uf",
              "valorizado", "valorizacion", "financiero", "financiera"):
        return "monto"
    return None


def clasificar_columna(texto):
    """Devuelve (campo, ambiguo_periodo). campo=None si no se reconoce."""
    t = normalizar(texto)
    if not t:
        return None, None
    # Los campos de texto se reconocen solo por el encabezado inferior (no por el grupo)
    tc = normalizar(str(texto).split(">")[-1])
    if _tiene(tc, "item", "items", "codigo", "cod", "n", "nro", "no", "num") and \
            _tipo_de(t) is None and _periodo_de(t) is None:
        return "item", None
    if _tiene(tc, "descripcion", "designacion", "detalle", "glosa", "partida", "partidas", "actividad",
              "descripcion partida"):
        return "descripcion", None
    if _tiene(tc, "unidad", "un", "ud", "und", "unid", "u") and _tipo_de(tc) not in ("pu", "monto"):
        return "unidad", None
    # El encabezado inferior manda; el de grupo completa lo que falte
    tipo = _tipo_de(tc) or _tipo_de(t)
    periodo = _periodo_de(tc) or _periodo_de(t)
    if tipo == "porc":
        return ("porcentaje_avance", None) if periodo in (None, "acumulado", "contrato") else (None, None)
    if tipo == "pu":
        return "precio_unitario", None
    if periodo == "contrato" or (periodo is None and tipo is not None):
        if tipo == "cant":
            return "cant_contrato", None
        if tipo == "monto":
            return "monto_contrato", None
        return None, None
    if periodo:
        if tipo == "cant":
            return {"anterior": "cant_anterior", "periodo": "cant_periodo", "acumulado": "cant_acumulada"}[periodo], None
        if tipo == "monto":
            return {"anterior": "monto_anterior", "periodo": "monto_periodo", "acumulado": "monto_acumulado"}[periodo], None
        return None, periodo  # "Anterior" sin indicar si es cantidad o monto
    return None, None


def a_numero(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, (datetime, date)):
        return None
    s = str(v).strip()
    if not s or s in ("-", "—") or s.startswith("#"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^0-9,.\-]", "", s)
    if not s or s in ("-", ".", ","):
        return None
    # Formato chileno 1.234.567,89 vs anglosajón 1,234,567.89
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        partes = s.split(",")
        s = s.replace(",", ".") if len(partes) == 2 and len(partes[1]) != 3 else s.replace(",", "")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.split(".")[1]) == 3 and len(s.split(".")[0]) <= 3):
        s = s.replace(".", "")
    try:
        n = float(s)
    except ValueError:
        return None
    return -abs(n) if neg else n


@dataclass
class ResultadoLectura:
    hojas: list
    hoja: str
    fila_encabezado: int  # 1-based
    columnas: list  # [(indice, texto)]
    mapeo: dict  # campo -> indice de columna (0-based)
    filas: list  # list[dict]
    total_excel: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    advertencias: list = field(default_factory=list)

    def mapeo_por_texto(self):
        textos = dict(self.columnas)
        return {c: textos.get(i, "") for c, i in self.mapeo.items()}


def _celdas(ws, max_filas=None):
    filas = []
    for r in ws.iter_rows(values_only=True, max_row=max_filas):
        filas.append(list(r))
    return filas


def _rellenar_combinadas(ws, filas):
    for rango in ws.merged_cells.ranges:
        r0, c0 = rango.min_row - 1, rango.min_col - 1
        if r0 >= len(filas):
            continue
        valor = filas[r0][c0] if c0 < len(filas[r0]) else None
        for r in range(rango.min_row - 1, min(rango.max_row, len(filas))):
            for c in range(rango.min_col - 1, rango.max_col):
                if c < len(filas[r]) and (r, c) != (r0, c0):
                    filas[r][c] = valor


def _es_texto(v):
    return isinstance(v, str) and v.strip() != ""


def _textos_encabezado(filas, idx):
    """Combina la fila de encabezado con hasta dos filas superiores (encabezados de grupo,
    típicamente celdas combinadas como "AVANCE FINANCIERO" > "Acumulados" > "A la fecha")."""
    fila = filas[idx]
    superiores = []
    for i in (idx - 1, idx - 2):
        # Solo filas contiguas: una fila vacía corta el encabezado de grupo
        if i < 0 or not any(_es_texto(v) for v in filas[i]):
            break
        superiores.insert(0, [None if (_es_texto(v) and v.strip().endswith(":")) else v for v in filas[i]])
    textos = []
    for c in range(len(fila)):
        partes = []
        for f in superiores:
            v = f[c] if c < len(f) else None
            if _es_texto(v):
                partes.append(v.strip())
        v = fila[c]
        if _es_texto(v):
            partes.append(v.strip())
        elif isinstance(v, (int, float)) and not partes:
            partes = []
        limpias = []
        for p in partes:
            if not limpias or normalizar(limpias[-1]) != normalizar(p):
                limpias.append(p)
        # Si la fila propia no tiene texto, solo vale como encabezado si la fila de arriba sí tiene
        if not _es_texto(v) and len(limpias) > 1:
            limpias = limpias[-1:]
        textos.append(" > ".join(limpias))
    return textos


def _mapeo_automatico(textos):
    mapeo, ambiguos = {}, []
    for i, t in enumerate(textos):
        campo, amb = clasificar_columna(t)
        if campo and campo not in mapeo:
            mapeo[campo] = i
        elif amb:
            ambiguos.append((i, amb))
    # "Anterior / Actual / Acumulado" sin tipo: si aparece dos veces, la primera es cantidad
    por_periodo = {}
    for i, p in ambiguos:
        por_periodo.setdefault(p, []).append(i)
    nombres = {"anterior": ("cant_anterior", "monto_anterior"), "periodo": ("cant_periodo", "monto_periodo"),
               "acumulado": ("cant_acumulada", "monto_acumulado")}
    for p, cols in por_periodo.items():
        cant, monto = nombres[p]
        if len(cols) >= 2:
            mapeo.setdefault(cant, cols[0])
            mapeo.setdefault(monto, cols[1])
        elif monto not in mapeo:
            mapeo[monto] = cols[0]
        else:
            mapeo.setdefault(cant, cols[0])
    return mapeo


def _puntaje(mapeo):
    claves = set(mapeo)
    p = len(claves)
    if "descripcion" in claves:
        p += 2
    if claves & {"monto_periodo", "monto_acumulado"}:
        p += 3
    return p


def _detectar_meta(filas_superiores):
    meta = {}
    texto = " | ".join(" ".join(str(v) for v in f if v not in (None, "")) for f in filas_superiores)
    tn = normalizar(texto)
    m = re.search(r"(?:estado de pago|e p|ep|eepp)\s*(?:n|no|nro|numero)?\s*(\d{1,3})\b", tn)
    if m:
        meta["numero"] = int(m.group(1))
    for nombre, num in MESES_TXT.items():
        m = re.search(nombre + r"\s*(?:de|del)?\s*(20\d{2})", tn)
        if m:
            meta["mes"], meta["anio"] = num, int(m.group(1))
            break
    if "mes" not in meta:
        for f in filas_superiores:
            for v in f:
                if isinstance(v, (datetime, date)):
                    meta["mes"], meta["anio"] = v.month, v.year
                    break
            if "mes" in meta:
                break
    return meta


def _es_fila_total(fila_dict):
    t = normalizar(f"{fila_dict.get('item') or ''} {fila_dict.get('descripcion') or ''}")
    return bool(re.match(r"^(sub ?)?total(es)?\b", t)) or t in ("total", "total neto", "neto") or \
        bool(re.search(r"\b(total (neto|general|obra|costo directo|ep|estado de pago)|costo directo)\b", t))


def _es_fila_impuesto(fila_dict):
    t = normalizar(f"{fila_dict.get('item') or ''} {fila_dict.get('descripcion') or ''}")
    return bool(re.search(r"\b(iva|gastos generales|utilidad(es)?|gg|retencion|retenciones|anticipo|"
                          r"devolucion|multa|multas|reajuste|descuento)\b", t)) and not fila_dict.get("unidad")


def leer_excel(datos, hoja=None, fila_encabezado=None, mapeo=None, mapeo_preferido=None):
    """Lee el archivo y devuelve ResultadoLectura.

    - hoja: nombre de hoja (si None se elige la que mejor parece un estado de pago)
    - fila_encabezado: 1-based (si None se detecta)
    - mapeo: campo -> índice de columna (si None se detecta)
    - mapeo_preferido: campo -> texto de encabezado (mapeo recordado del contrato)
    """
    wb = load_workbook(io.BytesIO(datos), data_only=True, read_only=False)
    hojas = [ws.title for ws in wb.worksheets if ws.sheet_state == "visible"] or wb.sheetnames

    candidatos = [hoja] if hoja in wb.sheetnames else hojas
    mejor = None
    for nombre in candidatos:
        ws = wb[nombre]
        filas = _celdas(ws, max_filas=(fila_encabezado or 60) + 2)
        _rellenar_combinadas(ws, filas)
        if not filas:
            continue
        ancho = max(len(f) for f in filas)
        filas = [f + [None] * (ancho - len(f)) for f in filas]
        if fila_encabezado and nombre == hoja:
            opciones = [fila_encabezado - 1]
        else:
            opciones = range(min(60, len(filas)))
        for idx in opciones:
            if idx >= len(filas):
                continue
            textos = _textos_encabezado(filas, idx)
            m = _mapeo_automatico(textos)
            pts = _puntaje(m)
            if mejor is None or pts > mejor[0]:
                mejor = (pts, nombre, idx, textos, m, filas)

    if mejor is None:
        raise ValueError("El archivo no tiene hojas con datos.")
    pts, nombre, idx, textos, auto, _ = mejor
    # Ahora sí, leer la hoja elegida completa
    ws = wb[nombre]
    filas = _celdas(ws, max_filas=5000)
    _rellenar_combinadas(ws, filas)
    ancho = max(len(f) for f in filas)
    filas = [f + [None] * (ancho - len(f)) for f in filas]
    adv = []
    if pts < 4:
        adv.append("No se reconocieron con seguridad los encabezados. Revisa la fila de encabezado y el mapeo de columnas.")

    columnas = [(i, t) for i, t in enumerate(textos) if t]
    if mapeo is None:
        mapeo = dict(auto)
        if mapeo_preferido:
            por_texto = {normalizar(t): i for i, t in columnas}
            recordado = {c: por_texto[normalizar(t)] for c, t in mapeo_preferido.items()
                         if t and normalizar(t) in por_texto}
            if len(recordado) >= max(2, len(mapeo_preferido) - 1):
                mapeo = recordado
    mapeo = {c: int(i) for c, i in mapeo.items() if i is not None and i != ""}

    # Datos
    resultado_filas, total_excel = [], {}
    vacias_seguidas = 0
    hay_unidad = "unidad" in mapeo
    for r in range(idx + 1, len(filas)):
        fila = filas[r]
        d = {}
        for campo, col in mapeo.items():
            v = fila[col] if col < len(fila) else None
            if campo in CAMPOS_TEXTO:
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
                d[campo] = str(v).strip() if v not in (None, "") else None
            else:
                d[campo] = a_numero(v)
        tiene_num = any(d.get(c) not in (None, 0) for c in CAMPOS_NUM)
        tiene_txt = any(d.get(c) for c in ("item", "descripcion"))
        if not tiene_num and not tiene_txt:
            vacias_seguidas += 1
            if vacias_seguidas >= 15 and resultado_filas:
                break
            continue
        vacias_seguidas = 0
        d["fila_excel"] = r + 1
        if _es_fila_total(d):
            if not total_excel:
                total_excel = {c: d.get(c) for c in CAMPOS_MONTO}
                total_excel["fila"] = r + 1
                total_excel["descripcion"] = d.get("descripcion") or d.get("item")
            d["tipo_fila"] = "resumen"
        elif total_excel:
            # Bajo el total: reajustes, IVA, descuentos, etc.
            if not tiene_num or not tiene_txt:
                continue
            d["tipo_fila"] = "resumen"
        elif not tiene_num:
            d["tipo_fila"] = "titulo"
        elif hay_unidad and not d.get("unidad") and not any(
                d.get(c) for c in ("cant_contrato", "cant_periodo", "cant_acumulada", "precio_unitario")):
            # Fila de capítulo con subtotales (ej. "I CONTRATO BASE"): no es una partida
            d["tipo_fila"] = "agrupador"
        else:
            d["tipo_fila"] = "partida"
        # porcentaje expresado como 0-1 -> 0-100
        if d.get("porcentaje_avance") is not None and abs(d["porcentaje_avance"]) <= 5 and \
                d["tipo_fila"] == "partida":
            d["porcentaje_avance"] *= 100
        if d["tipo_fila"] == "partida":
            completar_valores(d)
        resultado_filas.append(d)

    partidas_con_monto = [f for f in resultado_filas if f["tipo_fila"] == "partida"]
    if not partidas_con_monto:
        adv.append("No se encontraron partidas con montos bajo la fila de encabezados.")
    faltan = [c for c in ("monto_periodo", "monto_acumulado") if c not in mapeo]
    if len(faltan) == 2:
        adv.append("No se identificó la columna de monto del período ni la de monto acumulado.")

    meta = _detectar_meta(filas[:idx])
    resumen, meta_caratula = leer_caratula(wb)
    for k, v in meta_caratula.items():
        meta.setdefault(k, v)
    meta.update(_datos_generales(filas[:idx]))
    if resumen:
        meta["resumen"] = resumen
    return ResultadoLectura(hojas=hojas, hoja=nombre, fila_encabezado=idx + 1, columnas=columnas,
                            mapeo=mapeo, filas=resultado_filas, total_excel=total_excel, meta=meta,
                            advertencias=adv)


def completar_valores(f):
    """Deriva valores faltantes cuando es posible (sin sobrescribir los informados)."""
    def g(k):
        return f.get(k)
    if g("monto_contrato") is None and g("cant_contrato") is not None and g("precio_unitario") is not None:
        f["monto_contrato"] = g("cant_contrato") * g("precio_unitario")
    for pref, pu in (("monto", None), ("cant", None)):
        ant = f"{pref}_anterior"
        per = f"{pref}_periodo"
        acu = f"{pref}_acumulado" if pref == "monto" else "cant_acumulada"
        if g(acu) is None and g(ant) is not None and g(per) is not None:
            f[acu] = g(ant) + g(per)
        elif g(per) is None and g(acu) is not None and g(ant) is not None:
            f[per] = g(acu) - g(ant)
        elif g(ant) is None and g(acu) is not None and g(per) is not None:
            f[ant] = g(acu) - g(per)
    if g("precio_unitario") is not None:
        for c, m in (("cant_periodo", "monto_periodo"), ("cant_acumulada", "monto_acumulado"),
                     ("cant_anterior", "monto_anterior")):
            if g(m) is None and g(c) is not None:
                f[m] = g(c) * g("precio_unitario")
    return f


# ---------- Carátula (resumen del estado de pago) ----------
ETIQUETAS_CARATULA = [
    ("valor_contrato_inicial", r"valor (del )?contrato (inicial|original)"),
    ("aumentos_disminuciones", r"aumento(s)? y disminucion"),
    ("valor_contrato_vigente", r"valor vigente (del )?contrato"),
    ("cobrado_a_la_fecha", r"(valor )?cobrado hasta la fecha"),
    ("pagado_ep_anterior", r"(valor )?pagado al estado de pago anterior"),
    ("valor_presente_ep", r"valor del presente estado de pago sin reajuste"),
    ("reajuste_ep", r"reajustes? para este estado de pago"),
    ("reajustes_acumulados", r"total reajustes? acumulados?"),
    ("valor_presente_con_reajuste", r"valor del presente estado de pago con reajuste"),
    ("descuento_kpi", r"descuento kpi|multas?|descuentos?"),
    ("total_neto", r"total neto a pagar"),
    ("iva", r"^iva\b|\biva 19"),
    ("total_facturar", r"total a facturar|total a pagar"),
]

ETIQUETAS_TXT = {
    "valor_contrato_inicial": "Valor contrato inicial",
    "aumentos_disminuciones": "Aumentos y disminuciones",
    "valor_contrato_vigente": "Valor vigente del contrato",
    "cobrado_a_la_fecha": "Cobrado hasta la fecha (sin reajustes)",
    "pagado_ep_anterior": "Pagado al EP anterior",
    "valor_presente_ep": "Valor presente EP (sin reajustes)",
    "reajuste_ep": "Reajuste de este EP",
    "reajustes_acumulados": "Reajustes acumulados",
    "valor_presente_con_reajuste": "Valor presente EP (con reajustes)",
    "descuento_kpi": "Descuento KPI / multas",
    "total_neto": "Total neto a pagar",
    "iva": "IVA",
    "total_facturar": "Total a facturar",
}


def leer_caratula(wb):
    """Busca una hoja tipo "Carátula" y extrae los valores por su etiqueta."""
    resumen, meta = {}, {}
    hojas = [ws for ws in wb.worksheets if "caratula" in normalizar(ws.title)]
    for ws in hojas[:1]:
        for fila in ws.iter_rows(values_only=True, max_row=300):
            textos = [(i, v) for i, v in enumerate(fila) if _es_texto(v)]
            if not textos:
                continue
            etiqueta = normalizar(textos[0][1])
            for i, v in textos:
                tn = normalizar(v)
                m = re.search(r"contrato\s*(\d{6,})", tn)
                if m and "contrato" not in meta:
                    meta["contrato_caratula"] = m.group(1)
                m = re.search(r"fecha de termino\s*(\d{1,2})\s*(\d{1,2})\s*(\d{4})", tn)
                if m:
                    meta["fecha_termino"] = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
                m = re.search(r"fecha de inicio\s*(\d{1,2})\s*(\d{1,2})\s*(\d{4})", tn)
                if m:
                    meta["fecha_inicio"] = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
            numeros = [a_numero(v) for v in fila[textos[0][0] + 1:] if isinstance(v, (int, float))]
            if etiqueta.startswith("estado de pago") and numeros and "numero" not in meta:
                meta["numero"] = int(numeros[0])
            if not numeros:
                continue
            for clave, patron in ETIQUETAS_CARATULA:
                if clave not in resumen and re.search(patron, etiqueta):
                    resumen[clave] = numeros[-1]
                    break
    return resumen, meta


def _datos_generales(filas_superiores):
    """Etiquetas tipo "CONTRATO: 4600030884", "CONTRATISTA: ...", "Moneda: CLP"."""
    datos = {}
    claves = {"contrato": "contrato", "contratista": "contratista", "descripcion servicio": "servicio",
              "moneda": "moneda", "mandante": "mandante", "obra": "obra"}
    for fila in filas_superiores:
        for i, v in enumerate(fila):
            if not _es_texto(v):
                continue
            etiqueta = normalizar(v)
            if etiqueta in claves:
                for w in fila[i + 1:]:
                    if w not in (None, ""):
                        if isinstance(w, float) and w.is_integer():
                            w = int(w)
                        datos[claves[etiqueta]] = str(w).strip()
                        break
    return datos
