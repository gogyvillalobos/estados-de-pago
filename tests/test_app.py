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
    assert admin.get("/control", follow_redirects=True).status_code == 200
    r = admin.post("/contratos/1/componentes", {"n_g1": "Movimiento de tierras"}, follow_redirects=True)
    assert "Movimiento de tierras" in r.get_data(as_text=True)
    for url in ("/panel", "/contratos/1/reporte-mandante", "/contratos/1/reporte-mandante?hasta=2026-01", "/informe", "/informe?anio=2026&mes=1&contrato=1", "/estados?detenidos=1", f"/estados/{eid}"):
        assert admin.get(url).status_code == 200, url


def _pdf(texto):
    """PDF mínimo con texto (sin dependencias externas)."""
    contenido = f"BT /F1 12 Tf 50 700 Td ({texto}) Tj ET".encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>stream\n" % len(contenido) + contenido + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)
    return out


def test_control_documental(app, admin):
    from app.models import Contrato
    admin.post("/contratos/nuevo", {"codigo": "C-1", "nombre": "Edificio", "fecha_termino": "2030-12-31"}, follow_redirects=True)
    subir(admin, excel_simple("Enero 2026", 1), "ene.xlsx", contrato_id="1")
    with app.app_context():
        eid = EstadoPago.query.first().id
    def doc(ruta, texto):
        return admin.post("/api/documento", {"ep_id": str(eid), "ruta": ruta, "archivo": (io.BytesIO(_pdf(texto)), ruta.split("/")[-1])},
                          content_type="multipart/form-data").get_json()
    assert doc("EP/F30-1/certificado.pdf", "Certificado F30-1 periodo Julio 2025")["accion"] == "creado"
    assert doc("EP/Boleta Garantia/bg.pdf", "Boleta 123 Fecha de vencimiento 15/03/2026")["accion"] == "creado"
    admin.post(f"/estados/{eid}/reanalizar", {}, follow_redirects=True)
    with app.app_context():
        c = db.session.get(Contrato, 1)
        assert str(c.boleta_vencimiento) == "2026-03-15"
        tipos = {a.tipo for a in db.session.get(EstadoPago, eid).alertas}
        assert "f30_periodo" in tipos and "boleta_no_cubre" in tipos
    r = admin.get("/buscar?q=vencimiento").get_data(as_text=True)
    assert "bg.pdf" in r and "<mark>" in r
    assert admin.get("/panel").status_code == 200


def test_configuracion_correo(app, admin, monkeypatch):
    from app import correo
    enviados = []
    monkeypatch.setattr(correo, "enviar", lambda asunto, html, cfg=None: (enviados.append((asunto, html)) or (True, "ok")))
    r = admin.post("/admin/configuracion", {"accion": "correo", "activo": "1", "api_key": "re_prueba1234",
                                            "destinatarios": "a@b.cl", "al_cargar": "1", "mensual": "1", "dia_mensual": "1"}, follow_redirects=True)
    assert "••••••••1234" in r.get_data(as_text=True)
    admin.post("/admin/configuracion", {"accion": "plazos", "plazo_Recibido": "5"}, follow_redirects=True)
    admin.post("/contratos/nuevo", {"codigo": "C-1", "nombre": "Edificio"}, follow_redirects=True)
    ene = excel_simple("Enero 2026", 1)
    feb = excel_simple("Febrero 2026", 2, filas=[
        ("1.1", "Excavación", "m3", 100, 10000, 1000000, 450000, 100000, 550000),
        ("1.2", "Hormigón", "m3", 50, 80000, 4000000, 800000, 400000, 1200000)])
    admin.post("/estados/subir", {"contrato_id": "1", "archivos": [(io.BytesIO(ene), "e.xlsx"), (io.BytesIO(feb), "f.xlsx")]},
               content_type="multipart/form-data", follow_redirects=True)
    admin.get("/panel")  # el resumen mensual se envía una sola vez
    admin.get("/panel")
    asuntos = [a for a, _ in enviados]
    assert sum("crítica" in a for a in asuntos) == 1
    assert sum("Resumen mensual" in a for a in asuntos) == 1
    with app.app_context():
        from app.models import config_get
        assert config_get("plazos_flujo")["Recibido"] == 5


def test_programa_y_mandante(app, admin):
    from openpyxl import load_workbook
    from app.models import Contrato
    admin.post("/contratos/nuevo", {"codigo": "C-1", "nombre": "Edificio", "fecha_inicio": "2026-01-01",
                                    "fecha_termino": "2026-06-30"}, follow_redirects=True)
    subir(admin, excel_simple("Enero 2026", 1), "ene.xlsx", contrato_id="1")
    r = admin.get("/contratos/1/programa/plantilla")
    wb = load_workbook(io.BytesIO(r.data))
    ws = wb.active
    assert ws.max_row == 7  # encabezado + 6 meses
    for fila in range(2, 8):
        ws.cell(row=fila, column=2, value=1000000)
    buf = io.BytesIO(); wb.save(buf)
    r = admin.post("/contratos/1/programa", {"archivo": (io.BytesIO(buf.getvalue()), "prog.xlsx")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "Programa cargado: 6 meses" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Contrato, 1).programa["2026-03"] == 1000000
    html = admin.get("/contratos/1").get_data(as_text=True)
    assert "Programado" in html
    assert "Respecto del programa" in admin.get("/contratos/1/reporte-mandante").get_data(as_text=True)
    # Usuario mandante
    r = admin.post("/admin/usuarios/nuevo", {"email": "mandante@x.cl", "nombre": "Mandante", "rol": "mandante",
                                              "contratos": "1", "password": "Mandante123"}, follow_redirects=True)
    with app.app_context():
        u = Usuario.query.filter_by(email="mandante@x.cl").first()
        assert u.rol == "mandante" and u.contratos_ids == [1]
        u.debe_cambiar_password = False
        db.session.commit()
    m = Cliente(app)
    r = m.login("mandante@x.cl", "Mandante123")
    assert "Reporte de avance del contrato" in r.get_data(as_text=True)
    for url in ("/panel", "/estados", "/contratos/1", "/estados/1", "/admin/usuarios", "/buscar?q=a", "/contratos/2/reporte-mandante"):
        r = m.get(url)
        assert r.status_code == 302 and "/mandante" in r.headers["Location"], url
    html = m.get("/contratos/1/reporte-mandante").get_data(as_text=True)
    assert "Observaciones y control" not in html and "verObs" not in html
