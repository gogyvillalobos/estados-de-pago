import io

from openpyxl import Workbook

from app.excel_parser import leer_excel, a_numero, clasificar_columna
from conftest import excel_simple


def test_numeros_formato_chileno():
    assert a_numero("1.234.567") == 1234567
    assert a_numero("$ 1.234.567,89") == 1234567.89
    assert a_numero("1,234,567.89") == 1234567.89
    assert a_numero("(1.000)") == -1000
    assert a_numero("#DIV/0!") is None
    assert a_numero("12,5") == 12.5


def test_clasificacion_encabezados():
    assert clasificar_columna("AVANCE FINANCIERO > Acumulados > Anterior EP N° 12")[0] == "monto_anterior"
    assert clasificar_columna("AVANCE FISICO DE LAS PARTIDAS > Presente > E.P. N° 13")[0] == "cant_periodo"
    assert clasificar_columna("CONTRATO BASE > Precio > Total")[0] == "monto_contrato"
    assert clasificar_columna("Monto Acumulado")[0] == "monto_acumulado"
    assert clasificar_columna("P.U.")[0] == "precio_unitario"
    assert clasificar_columna("Ítem")[0] == "item"


def test_formato_generico():
    r = leer_excel(excel_simple())
    assert r.fila_encabezado == 5
    for campo in ("item", "descripcion", "monto_anterior", "monto_periodo", "monto_acumulado", "monto_contrato"):
        assert campo in r.mapeo
    partidas = [f for f in r.filas if f["tipo_fila"] == "partida"]
    assert len(partidas) == 2
    assert r.meta["numero"] == 1 and r.meta["mes"] == 1 and r.meta["anio"] == 2026
    assert r.total_excel["monto_acumulado"] == 1300000


def test_encabezado_dos_niveles_ambiguo():
    wb = Workbook()
    ws = wb.active
    ws.append(["", "", "CANTIDADES", None, None, "MONTOS", None, None])
    ws.merge_cells("C1:E1")
    ws.merge_cells("F1:H1")
    ws.append(["Item", "Partida", "Anterior", "Actual", "Acumulado", "Anterior", "Actual", "Acumulado"])
    ws.append(["A1", "Muro", 1, 2, 3, 100, 200, 300])
    buf = io.BytesIO()
    wb.save(buf)
    r = leer_excel(buf.getvalue())
    assert r.mapeo["cant_anterior"] == 2 and r.mapeo["monto_anterior"] == 5
    assert r.mapeo["monto_acumulado"] == 7
    assert r.filas[0]["monto_periodo"] == 200
