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

    # Duplicado sin reemplazar -> rechazado
    r = admin.post("/estados/subir", {"contrato_id": "1", "archivos": (io.BytesIO(ene), "ene.xlsx")},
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
