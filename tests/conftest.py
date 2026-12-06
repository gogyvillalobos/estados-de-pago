import io
import os
import re
import sys

import pytest
from openpyxl import Workbook

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def excel_simple(mes_txt="Enero 2026", numero=1, filas=None, total=True, caratula=None):
    """Excel de un formato genérico (distinto al de Codelco) para probar la lectura flexible."""
    wb = Workbook()
    ws = wb.active
    ws.title = "EP"
    ws.append(["ESTADO DE PAGO N° %d" % numero])
    ws.append(["Obra:", "Edificio Los Robles"])
    ws.append(["Período:", mes_txt])
    ws.append([])
    ws.append(["Ítem", "Descripción", "Unidad", "Cantidad", "P.U.", "Total",
               "Monto Anterior", "Monto Actual", "Monto Acumulado"])
    filas = filas or [
        ("1.1", "Excavación", "m3", 100, 10000, 1000000, 200000, 300000, 500000),
        ("1.2", "Hormigón", "m3", 50, 80000, 4000000, 0, 800000, 800000),
    ]
    for f in filas:
        ws.append(list(f))
    if total:
        ws.append([None, "TOTAL", None, None, None,
                   sum(f[5] for f in filas), sum(f[6] for f in filas), sum(f[7] for f in filas),
                   sum(f[8] for f in filas)])
    if caratula:
        wc = wb.create_sheet("Carátula")
        for k, v in caratula:
            wc.append([k, None, v])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def app(tmp_path):
    os.environ["ADMIN_EMAIL"] = "admin@test.cl"
    os.environ["ADMIN_PASSWORD"] = "Inicial123"
    from app import create_app
    app = create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path}/test.db", "TESTING": True})
    yield app


def token(html):
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


class Cliente:
    def __init__(self, app):
        self.c = app.test_client()
        self.t = None

    def get(self, url, **kw):
        r = self.c.get(url, **kw)
        m = re.search(r'name="_csrf" value="([^"]+)"', r.get_data(as_text=True)) if r.mimetype == "text/html" else None
        if m:
            self.t = m.group(1)
        return r

    def post(self, url, data=None, **kw):
        if self.t is None:
            self.get("/login")
        data = dict(data or {})
        data["_csrf"] = self.t
        r = self.c.post(url, data=data, **kw)
        m = re.search(r'name="_csrf" value="([^"]+)"', r.get_data(as_text=True)) if r.mimetype == "text/html" else None
        if m:
            self.t = m.group(1)
        return r

    def login(self, email, pw, nueva=None):
        self.get("/login")
        r = self.post("/login", {"email": email, "password": pw}, follow_redirects=True)
        if nueva:
            r = self.post("/perfil/password", {"actual": pw, "nueva": nueva, "confirmar": nueva},
                          follow_redirects=True)
        return r


@pytest.fixture
def admin(app):
    c = Cliente(app)
    c.login("admin@test.cl", "Inicial123", nueva="Admin12345")
    return c
