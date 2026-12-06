"""Pruebas con los EP reales del contrato 4600030884 (se omiten si los archivos no están)."""
import glob
import io
import os

import pytest

from app.models import EstadoPago

CARPETA = os.environ.get("EJEMPLOS_EDP", "/tmp/edp_src/ejemplos EDP")
ARCHIVOS = sorted(glob.glob(os.path.join(CARPETA, "**", "4600030884 EDP *.xlsx"), recursive=True))

pytestmark = pytest.mark.skipif(len(ARCHIVOS) < 3, reason="Archivos de ejemplo no disponibles")


def test_edp_reales(app, admin):
    data = {"contrato_id": "auto", "archivos": [(io.BytesIO(open(f, "rb").read()), os.path.basename(f)) for f in ARCHIVOS]}
    r = admin.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        eps = EstadoPago.query.order_by(EstadoPago.mes).all()
        assert [(e.numero, e.mes) for e in eps] == [(12, 9), (13, 10), (14, 11)]
        assert eps[1].monto_acumulado == 1847018317
        assert eps[1].contrato.codigo == "4600030884"
        oct_tipos = {a.tipo for a in eps[1].alertas}
        # Gastos Reembolsables: acumulado sep 8.280.000 vs anterior oct 6.840.000
        assert "acumulado_no_calza" in oct_tipos and "caratula_no_calza" in oct_tipos
        assert not eps[2].alertas.filter_by(severidad="critica").count()


def test_fisico_financiero(app, admin):
    data = {"contrato_id": "auto", "archivos": [(io.BytesIO(open(f, "rb").read()), os.path.basename(f)) for f in ARCHIVOS]}
    admin.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        ep = EstadoPago.query.order_by(EstadoPago.mes).first()
        eid = ep.id
        assert ep.alertas.filter_by(tipo="cantidad_sobre_contrato").count() == 1
    html = admin.get(f"/estados/{eid}").get_data(as_text=True)
    assert "Avance físico vs financiero" in html


def test_reajustes(app, admin):
    data = {"contrato_id": "auto", "archivos": [(io.BytesIO(open(f, "rb").read()), os.path.basename(f)) for f in ARCHIVOS]}
    admin.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        eps = EstadoPago.query.order_by(EstadoPago.mes).all()
        assert not any(e.alertas.filter_by(tipo="reajuste_porcentaje").count() for e in eps)
        assert eps[2].alertas.filter_by(tipo="reajuste_cambio").count() == 1
        cid = eps[0].contrato_id
    html = admin.get(f"/contratos/{cid}").get_data(as_text=True)
    assert "Reajustes netos pagados por mes" in html and "Verificación de reajustes" in html
    assert "Reajustes netos pagados por mes" in admin.get("/panel").get_data(as_text=True)


def test_correcciones_y_excel(app, admin):
    import zipfile
    from openpyxl import load_workbook
    from app.models import Correccion, Partida
    data = {"contrato_id": "auto", "archivos": [(io.BytesIO(open(f, "rb").read()), os.path.basename(f)) for f in ARCHIVOS]}
    admin.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        eps = EstadoPago.query.order_by(EstadoPago.mes).all()
        oct_, sep = eps[1], eps[0]
        p = oct_.partidas.filter(Partida.descripcion.ilike("%reembolsable%"), Partida.tipo_fila == "partida").first()
        assert p is not None and p.monto_anterior == 6840000
        pid, fila, eid, sid = p.id, p.fila_excel, oct_.id, sep.id
        assert oct_.alertas.filter_by(tipo="acumulado_no_calza").count()
    assert "Corregir cifras" in admin.get(f"/estados/{eid}").get_data(as_text=True)
    assert admin.get(f"/estados/{eid}/corregir").status_code == 200
    # Sin motivo no guarda
    admin.post(f"/estados/{eid}/corregir", {f"p_{pid}_monto_anterior": "8.280.000"}, follow_redirects=True)
    with app.app_context():
        assert db_get(Partida, pid).monto_anterior == 6840000
    r = admin.post(f"/estados/{eid}/corregir", {f"p_{pid}_monto_anterior": "8.280.000", f"p_{pid}_monto_acumulado": "9.720.000",
                                                "r_pagado_ep_anterior": "1.680.255.552", "motivo": "Corrige gastos reembolsables"},
                   follow_redirects=True)
    assert "corregido" in r.get_data(as_text=True)
    with app.app_context():
        oct_ = db_get(EstadoPago, eid)
        assert db_get(Partida, pid).monto_anterior == 8280000
        assert oct_.correcciones.count() == 3
        assert not oct_.alertas.filter_by(tipo="acumulado_no_calza").filter(
            __import__("app.models", fromlist=["Alerta"]).Alerta.item == db_get(Partida, pid).item).count()
    r = admin.get(f"/estados/{eid}/excel-corregido")
    assert r.status_code == 200 and "corregido" in r.headers["Content-Disposition"]
    wb = load_workbook(io.BytesIO(r.data))
    assert "Correcciones" in wb.sheetnames and wb["Correcciones"].max_row == 4
    with app.app_context():
        ep = db_get(EstadoPago, eid)
        ws = wb[ep.hoja]
        fila = db_get(Partida, pid).fila_excel
        valores = [c.value for c in ws[fila]]
        assert 8280000 in valores and 9720000 in valores
        assert ws.cell(row=fila, column=valores.index(8280000) + 1).comment is not None
    r = admin.get(f"/contratos/{db_contrato(app, eid)}/excel-corregidos.zip")
    nombres = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert len(nombres) == 3 and sum("corregido" in n for n in nombres) == 1


def db_get(modelo, i):
    from app.models import db
    return db.session.get(modelo, i)


def db_contrato(app, eid):
    with app.app_context():
        return db_get(EstadoPago, eid).contrato_id


def test_control_gestion(app, admin):
    data = {"contrato_id": "auto", "archivos": [(io.BytesIO(open(f, "rb").read()), os.path.basename(f)) for f in ARCHIVOS]}
    admin.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        from app.models import Contrato
        from app.gestion import componentes
        c = Contrato.query.first()
        comps = componentes(c, c.estados_ordenados())
        cid = c.id
        assert abs(sum(x["acumulado"] for x in comps) - c.estados_ordenados()[-1].monto_acumulado) < 1
    html = admin.get(f"/contratos/{cid}").get_data(as_text=True)
    assert "Control por componente" in html and "Curva S" in html and "Trazabilidad" in html
    html = admin.get(f"/contratos/{cid}/reporte-mandante").get_data(as_text=True)
    assert "Resumen ejecutivo" in html and "Avance por componente" in html
