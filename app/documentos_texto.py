"""Extracción de texto de documentos (PDF) y detección de períodos y fechas de vencimiento."""
import io
import re
from datetime import date

import unicodedata

MESES_TXT = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre"]
_ABREV = {m[:3]: i + 1 for i, m in enumerate(MESES_TXT)}
_ABREV["set"] = 9
MAX_PAGINAS = 40
MAX_CHARS = 300_000


def normalizar(texto):
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(t.split())


def extraer_texto(nombre, datos):
    """Texto de un PDF digital. Los PDF escaneados (imagen) devuelven cadena vacía."""
    if not datos or not (nombre or "").lower().endswith(".pdf"):
        return None
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(datos))
        partes = []
        for pag in r.pages[:MAX_PAGINAS]:
            partes.append(pag.extract_text() or "")
            if sum(len(p) for p in partes) > MAX_CHARS:
                break
        return "\n".join(partes)[:MAX_CHARS].replace("\x00", "")
    except Exception as e:  # PDF dañado o cifrado
        print(f"[estados-de-pago] no se pudo leer {nombre}: {e}")
        return ""


def detectar_periodos(texto):
    """Conjunto de (año, mes) mencionados en el texto: 'octubre 2025', 'oct-2025', '10/2025'."""
    t = normalizar(texto or "")
    encontrados = set()
    for m in re.finditer(r"\b(" + "|".join(MESES_TXT) + r"|" + "|".join(_ABREV) + r")[a-z]*\.?\s*(?:de\s+|del\s+|-|/)?\s*(20\d\d)\b", t):
        mes = _ABREV.get(m.group(1)[:3])
        if mes:
            encontrados.add((int(m.group(2)), mes))
    for m in re.finditer(r"(?<![\d/.-])(0?[1-9]|1[0-2])[/-](20\d\d)\b", t):
        encontrados.add((int(m.group(2)), int(m.group(1))))
    return encontrados


def _fechas(t):
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](20\d\d)\b", t):
        try:
            yield m.start(), date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{1,2})\s+de\s+(" + "|".join(MESES_TXT) + r")\s+(?:de\s+|del\s+)?(20\d\d)\b", t):
        try:
            yield m.start(), date(int(m.group(3)), MESES_TXT.index(m.group(2)) + 1, int(m.group(1)))
        except ValueError:
            pass


def detectar_vencimiento(texto):
    """Fecha de vencimiento de una boleta de garantía: la fecha más cercana después de 'vence/vencimiento/hasta'."""
    t = normalizar(texto or "")
    claves = [m.end() for m in re.finditer(r"venc\w*|valid\w* hasta|vigen\w* hasta|vigencia|hasta el", t)]
    if not claves:
        return None
    mejor = None
    for pos, f in _fechas(t):
        for k in claves:
            if 0 <= pos - k <= 80 and (mejor is None or pos - k < mejor[0]):
                mejor = (pos - k, f)
    return mejor[1] if mejor else None
