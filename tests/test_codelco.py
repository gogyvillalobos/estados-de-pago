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
