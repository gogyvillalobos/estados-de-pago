import io

from app.models import db, EstadoPago, Alerta, Usuario
from conftest import excel_simple, Cliente


def subir(cliente, datos, nombre, **extra):
    data = {"contrato_id": "auto", "archivos": (io.BytesIO(datos), nombre)}
    data.update(extra)
    return cliente.post("/estados/subir", data, content_type="multipart/form-data", follow_redirects=True)


def test_login_obligatorio(app):
    c = app.test_client()
    r = c.get("/panel")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_login_incorrecto(app):
    c = Cliente(app)
    r = c.login("admin@test.cl", "malaclave1")
    assert "incorrectos" in r.get_data(as_text=True)


def test_csrf(app, admin):
    r = admin.c.post("/admin/usuarios/nuevo", data={"email": "x@x.cl", "nombre": "X"})
    assert r.status_code == 400


def test_flujo_acumulados(app, admin):
    # Necesita contrato: el formato genérico no trae N° de contrato -> se crea uno
    r = admin.post("/contratos/nuevo", {"codigo": "C-1", "nombre": "Edificio"}, follow_redirects=True)
    assert r.status_code == 200
    ene = excel_simple("Enero 2026", 1)
    # Febrero: la partida 1.1 parte con 450.000 en vez de 500.000 (descuadre)
    feb = excel_simple("Febrero 2026", 2, filas=[
        ("1.1", "Excavación", "m3", 100, 10000, 1000000, 450000, 100000, 550000),
        ("1.2", "Hormigón", "m3", 50, 80000, 4000000, 800000, 400000, 1200000),
    ])
    r = admin.post("/estados/subir", {"contrato_id": "1", "archivos": [(io.BytesIO(feb), "feb.xlsx"), (io.BytesIO(ene), "ene.xlsx")]},
                   content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        eps = EstadoPago.query.order_by(EstadoPago.mes).all()
        assert [e.mes for e in eps] == [1, 2]
        assert eps[0].monto_acumulado == 1300000
        tipos = {a.tipo for a in eps[1].alertas}
        assert "acumulado_no_calza" in tipos
        assert "acumulado_total_no_calza" in tipos
        a = eps[1].alertas.filter_by(tipo="acumulado_no_calza").first()
        assert a.valor_esperado == 500000 and a.valor_encontrado == 450000
        assert not eps[0].alertas.filter_by(severidad="critica").count()
        eid = eps[1].id
    for url in ("/panel", "/estados", f"/estados/{eid}", "/alertas", "/contratos/1",
                "/contratos/1/exportar", f"/estados/{eid}/exportar", "/panel/exportar?anio=2026"):
        assert admin.get(url).status_code == 200, url

    # Mismo archivo -> se reconoce como ya cargado
    r = admin.post("/estados/subir", {"contrato_id": "1", "archivos": (io.BytesIO(ene), "ene.xlsx")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "ya estaba cargado" in r.get_data(as_text=True)
    # Otra versión del mismo mes sin reemplazar -> rechazado
    ene2 = excel_simple("Enero 2026", 1, filas=[("1.1", "Excavación", "m3", 100, 10000, 1000000, 200000, 300000, 500000)])
    r = admin.post("/estados/subir", {"contrato_id": "1", "archivos": (io.BytesIO(ene2), "ene.xlsx")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "ya existe" in r.get_data(as_text=True)

    # Corregir febrero (reemplazar) -> desaparece el descuadre
    feb_ok = excel_simple("Febrero 2026", 2, filas=[
        ("1.1", "Excavación", "m3", 100, 10000, 1000000, 500000, 100000, 600000),
        ("1.2", "Hormigón", "m3", 50, 80000, 4000000, 800000, 400000, 1200000),
    ])
    admin.post("/estados/subir", {"contrato_id": "1", "reemplazar": "1", "archivos": (io.BytesIO(feb_ok), "feb.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    with app.app_context():
        ep = EstadoPago.query.filter_by(mes=2).first()
        assert not ep.alertas.filter_by(severidad="critica").count()


def test_fila_que_no_cuadra(app, admin):
    admin.post("/contratos/nuevo", {"codigo": "C-2", "nombre": "Otro"})
    datos = excel_simple(filas=[("1", "Partida", "gl", 1, 1000, 1000, 100, 200, 400)])
    subir(admin, datos, "x.xlsx", contrato_id="1")
    with app.app_context():
        assert Alerta.query.filter_by(tipo="fila_no_cuadra").count() == 1


def test_revision_de_mapeo(app, admin):
    admin.post("/contratos/nuevo", {"codigo": "C-3", "nombre": "Otro"})
    r = subir(admin, excel_simple(), "x.xlsx", contrato_id="1", revisar="1")
    assert "Revisar lectura" in r.get_data(as_text=True)
    with app.app_context():
        from app.models import CargaTemporal
        cid = CargaTemporal.query.first().id
    r = admin.post(f"/estados/carga/{cid}", {"accion": "confirmar", "hoja": "EP", "hoja_previa": "EP",
                                             "fila_encabezado": "5", "fila_previa": "5", "mes": "1", "anio": "2026",
                                             **{f"map_{c}": str(i) for c, i in
                                                {"item": 0, "descripcion": 1, "monto_anterior": 6,
                                                 "monto_periodo": 7, "monto_acumulado": 8}.items()}},
                   follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        ep = EstadoPago.query.first()
        assert ep and ep.monto_periodo == 1100000


def test_roles_y_usuarios(app, admin):
    r = admin.post("/admin/usuarios/nuevo", {"email": "user@test.cl", "nombre": "Usuario", "rol": "usuario",
                                             "password": "Clave1234"}, follow_redirects=True)
    assert "creado" in r.get_data(as_text=True)
    u = Cliente(app)
    r = u.login("user@test.cl", "Clave1234", nueva="Clave5678")
    assert r.status_code == 200
    r = u.get("/admin/usuarios", follow_redirects=True)
    assert "requiere perfil administrador" in r.get_data(as_text=True)
    assert u.get("/panel").status_code == 200
    assert u.get("/estados/subir").status_code == 200
    # Admin restablece contraseña -> usuario debe cambiarla
    with app.app_context():
        uid = Usuario.query.filter_by(email="user@test.cl").first().id
    admin.get(f"/admin/usuarios/{uid}")
    admin.post(f"/admin/usuarios/{uid}/password", {"password": "Temporal99"})
    u2 = Cliente(app)
    r = u2.login("user@test.cl", "Temporal99")
    assert "nueva contraseña" in r.get_data(as_text=True).lower()
    # Desactivar
    admin.post(f"/admin/usuarios/{uid}/eliminar", {})
    u3 = Cliente(app)
    r = u3.login("user@test.cl", "Temporal99")
    assert "incorrectos" in r.get_data(as_text=True)


def test_admin_desde_variables(tmp_path, monkeypatch):
    from app import create_app
    from conftest import Cliente
    url = f"sqlite:///{tmp_path}/r.db"
    monkeypatch.setenv("ADMIN_EMAIL", "admin@test.cl")
    monkeypatch.setenv("ADMIN_PASSWORD", "Inicial123")
    create_app({"SQLALCHEMY_DATABASE_URI": url, "TESTING": True})
    # Cambiar las variables (como en Vercel) restablece/crea el admin una sola vez
    monkeypatch.setenv("ADMIN_EMAIL", "rvillalobos")
    monkeypatch.setenv("ADMIN_PASSWORD", "OtraClave99")
    app = create_app({"SQLALCHEMY_DATABASE_URI": url, "TESTING": True})
    c = Cliente(app)
    r = c.login("rvillalobos", "OtraClave99")
    assert "Panel" in r.get_data(as_text=True)
    # El usuario cambia su clave; un nuevo arranque con las mismas variables no la pisa
    c.post("/perfil/password", {"actual": "OtraClave99", "nueva": "Nueva777x", "confirmar": "Nueva777x"})
    app2 = create_app({"SQLALCHEMY_DATABASE_URI": url, "TESTING": True})
    r = Cliente(app2).login("rvillalobos", "Nueva777x")
    assert "Panel" in r.get_data(as_text=True)


def test_admin_bootstrap(app):
    from conftest import Cliente
    r = Cliente(app).login("rvillalobosg@gmail.com", "Emiliano2021")
    assert "Panel" in r.get_data(as_text=True)


def test_zip_api(app, admin):
    """Simula lo que hace el navegador al abrir un .zip: envía cada Excel y documento por separado."""
    import json as _json
    admin.post("/contratos/nuevo", {"codigo": "C-9", "nombre": "Zip"})
    admin.get("/estados/subir/zip")
    tok = admin.t
    h = {"X-CSRF-Token": tok}
    ene = excel_simple("Enero 2026", 1)
    r = admin.c.post("/api/excel", data={"archivo": (io.BytesIO(ene), "EP 1.xlsx"), "contrato_id": "1",
                                          "fecha": "2026-02-01T10:00:00Z", "ruta": "hist/EdP 1 enero/EP 1.xlsx"},
                     headers=h, content_type="multipart/form-data")
    j = r.get_json()
    assert j["accion"] == "creado" and j["numero"] == 1
    # Versión más antigua del mismo mes -> omitida; más nueva -> reemplaza
    ene_b = excel_simple("Enero 2026", 1, filas=[("1.1", "Excavación", "m3", 100, 10000, 1000000, 200000, 100000, 300000)])
    r = admin.c.post("/api/excel", data={"archivo": (io.BytesIO(ene_b), "EP 1 v0.xlsx"), "contrato_id": "1",
                                          "fecha": "2026-01-15T10:00:00Z"}, headers=h, content_type="multipart/form-data")
    assert r.get_json()["accion"] == "omitido"
    r = admin.c.post("/api/excel", data={"archivo": (io.BytesIO(ene_b), "EP 1 v2.xlsx"), "contrato_id": "1",
                                          "fecha": "2026-03-01T10:00:00Z"}, headers=h, content_type="multipart/form-data")
    assert r.get_json()["accion"] == "reemplazado"
    eid = r.get_json()["ep_id"]
    # Un Excel que no es EP se omite
    from openpyxl import Workbook
    wb = Workbook(); wb.active.append(["hola", "mundo"]); b = io.BytesIO(); wb.save(b)
    r = admin.c.post("/api/excel", data={"archivo": (io.BytesIO(b.getvalue()), "otro.xlsx")}, headers=h,
                     content_type="multipart/form-data")
    assert r.get_json()["accion"] == "omitido"
    # Documentos
    r = admin.c.post("/api/documento", data={"archivo": (io.BytesIO(b"%PDF-1"), "c.pdf"), "ep_id": str(eid),
                                              "ruta": "hist/EdP 1 enero/a) Caratula/c.pdf"}, headers=h,
                     content_type="multipart/form-data")
    assert r.get_json()["accion"] == "creado"
    admin.c.post("/api/carpeta", data=_json.dumps({"ep_ids": [eid]}), headers={**h, "Content-Type": "application/json"})
    with app.app_context():
        ep = db.session.get(EstadoPago, eid)
        a = ep.alertas.filter_by(tipo="documentacion_incompleta").first()
        assert a and "F30" in a.mensaje and "Carátula" not in a.mensaje
    assert admin.get(f"/estados/{eid}").status_code == 200


def test_flujo_aprobacion(app, admin):
    admin.post("/contratos/nuevo", {"codigo": "C-1", "nombre": "Edificio"}, follow_redirects=True)
    subir(admin, excel_simple("Enero 2026", 1), "ene.xlsx", contrato_id="1")
    with app.app_context():
        ep = EstadoPago.query.first()
        eid, estado = ep.id, ep.estado
    assert estado == "Recibido"
    r = admin.post(f"/estados/{eid}/flujo", {"estado": "En revisión", "comentario": ""}, follow_redirects=True)
    assert r.status_code == 200
    # Observado exige comentario
    admin.post(f"/estados/{eid}/flujo", {"estado": "Observado", "comentario": ""}, follow_redirects=True)
    with app.app_context():
        assert db.session.get(EstadoPago, eid).estado == "En revisión"
    admin.post(f"/estados/{eid}/flujo", {"estado": "Observado", "comentario": "Falta F30"}, follow_redirects=True)
    # Salto no permitido
    admin.post(f"/estados/{eid}/flujo", {"estado": "Pagado", "comentario": ""}, follow_redirects=True)
    with app.app_context():
        ep = db.session.get(EstadoPago, eid)
        assert ep.estado == "Observado"
        assert ep.historial.count() >= 2
    admin.post(f"/estados/{eid}/responsable", {"responsable_id": "1"}, follow_redirects=True)
    for url in ("/panel", "/estados?detenidos=1", f"/estados/{eid}"):
        assert admin.get(url).status_code == 200, url
