import io
import json
import re
from datetime import datetime

from flask import (Blueprint, render_template, request, redirect, url_for, flash, send_file, abort, jsonify)
from flask_login import login_required, current_user

from .models import (db, Contrato, EstadoPago, Partida, Alerta, CargaTemporal, ESTADOS_EP, MESES, FLUJO,
                     HistorialEstado, Usuario, ahora)
from .excel_parser import leer_excel, CAMPOS, normalizar
from .analisis import analizar
from .utils import admin_required, registrar

bp = Blueprint("estados", __name__)

EXT_PERMITIDAS = (".xlsx", ".xlsm")


# ---------------- Listado ----------------
@bp.route("/estados")
@login_required
def lista():
    q = EstadoPago.query.join(Contrato)
    cid = request.args.get("contrato", type=int)
    anio = request.args.get("anio", type=int)
    estado = request.args.get("estado")
    if cid:
        q = q.filter(EstadoPago.contrato_id == cid)
    if anio:
        q = q.filter(EstadoPago.anio == anio)
    if estado:
        q = q.filter(EstadoPago.estado == estado)
    estados = q.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc(), Contrato.codigo).all()
    from .reportes import plazos_flujo
    plazos = plazos_flujo()
    if request.args.get("detenidos"):
        estados = [e for e in estados if e.estado != "Pagado" and plazos.get(e.estado)
                   and e.dias_en_estado > plazos[e.estado]]
    anios = sorted({a for (a,) in db.session.query(EstadoPago.anio).distinct()}, reverse=True)
    pendientes = CargaTemporal.query.filter_by(usuario_id=current_user.id).order_by(CargaTemporal.creado).all()
    return render_template("estados/lista.html", estados=estados, contratos=Contrato.query.order_by(Contrato.codigo).all(),
                           anios=anios, f_contrato=cid, f_anio=anio, f_estado=estado, pendientes=pendientes,
                           plazos=plazos, f_detenidos=bool(request.args.get("detenidos")))


# ---------------- Carga ----------------
def _contrato_desde_meta(meta):
    codigo = str(meta.get("contrato") or meta.get("contrato_caratula") or "").strip()
    if not codigo:
        return None
    c = Contrato.query.filter_by(codigo=codigo).first()
    if c:
        return c
    resumen = meta.get("resumen") or {}
    c = Contrato(codigo=codigo, nombre=meta.get("servicio") or f"Contrato {codigo}",
                 contratista=meta.get("contratista"), mandante=meta.get("mandante"),
                 moneda=meta.get("moneda") or "CLP",
                 monto_contrato=resumen.get("valor_contrato_vigente") or resumen.get("valor_contrato_inicial"))
    for campo in ("fecha_inicio", "fecha_termino"):
        if meta.get(campo):
            try:
                setattr(c, campo, datetime.strptime(meta[campo], "%Y-%m-%d").date())
            except ValueError:
                pass
    db.session.add(c)
    db.session.flush()
    registrar("contrato_creado", f"{codigo} (desde archivo)")
    return c


@bp.route("/estados/subir", methods=["GET", "POST"])
@login_required
def subir():
    contratos = Contrato.query.filter_by(activo=True).order_by(Contrato.codigo).all()
    if request.method == "GET":
        return render_template("estados/subir.html", contratos=contratos, anio_actual=datetime.now().year)

    archivos = [f for f in request.files.getlist("archivos") if f and f.filename]
    if not archivos:
        flash("Selecciona al menos un archivo Excel.", "danger")
        return redirect(url_for("estados.subir"))
    anio_form = request.form.get("anio", type=int)
    mes_form = request.form.get("mes", type=int)
    if len(archivos) > 1 and (anio_form or mes_form):
        flash("Con varios archivos a la vez, el año y mes se detectan desde cada archivo.", "info")
        anio_form = mes_form = None
    opciones = dict(contrato_sel=request.form.get("contrato_id"), anio=anio_form, mes=mes_form,
                    revisar=bool(request.form.get("revisar")),
                    reemplazar=bool(request.form.get("reemplazar")) and current_user.es_admin)

    lecturas = []
    for f in archivos:
        lec = _leer(f.filename, f.read())
        if "error" in lec:
            flash(lec["error"], "danger")
        else:
            lecturas.append(lec)
    # Guardar en orden cronológico para que cada mes se compare con el anterior
    lecturas.sort(key=lambda x: (anio_form or x["r"].meta.get("anio") or 0, mes_form or x["r"].meta.get("mes") or 0))
    resultados = [procesar_excel(lec, **opciones) for lec in lecturas]
    db.session.commit()

    revisar = [x for x in resultados if x["accion"] == "revisar"]
    guardados = [x for x in resultados if x["accion"] in ("creado", "reemplazado")]
    _avisar([x["ep_id"] for x in guardados if x.get("ep_id")])
    for x in resultados:
        cat = {"creado": "success", "reemplazado": "success", "omitido": "info", "revisar": "info"}.get(x["accion"], "danger")
        if x.get("criticas"):
            cat = "warning"
        flash(x["mensaje"], cat)
    if revisar:
        return redirect(revisar[0]["url"])
    if len(guardados) == 1:
        return redirect(url_for("estados.detalle", eid=guardados[0]["ep_id"]))
    return redirect(url_for("estados.lista"))


def _leer(nombre, datos):
    if not nombre.lower().endswith(EXT_PERMITIDAS):
        return {"error": f"{nombre}: formato no admitido (usa .xlsx, .xlsm o un .zip)."}
    try:
        return {"nombre": nombre, "datos": datos, "r": leer_excel(datos)}
    except Exception as e:  # archivo corrupto o no es Excel
        return {"error": f"{nombre}: no se pudo leer el archivo ({e})."}


def procesar_excel(lec, contrato_sel=None, anio=None, mes=None, revisar=False, reemplazar=False,
                   fecha_archivo=None, ruta=None, solo_mas_nuevo=False, desde_zip=False):
    """Guarda un Excel ya leído. Devuelve un dict con accion: creado | reemplazado | omitido | revisar | error."""
    import hashlib
    nombre, datos, r = lec["nombre"], lec["datos"], lec["r"]
    meta = r.meta
    if desde_zip and (r.advertencias or not r.filas):
        return {"accion": "omitido", "archivo": nombre,
                "mensaje": f"{nombre}: no parece un estado de pago (no se reconocieron sus columnas); se omitió."}
    if contrato_sel and contrato_sel != "auto":
        contrato = db.session.get(Contrato, int(contrato_sel))
    else:
        contrato = _contrato_desde_meta(meta)
    anio = anio or meta.get("anio")
    mes = mes or meta.get("mes")
    if not contrato or not anio or not mes:
        faltan = [n for n, v in (("contrato", contrato), ("año", anio), ("mes", mes)) if not v]
        return {"accion": "error", "archivo": nombre,
                "mensaje": f"{nombre}: no se pudo detectar {', '.join(faltan)}. Súbelo desde el formulario indicándolo."}
    sha = hashlib.sha256(datos).hexdigest()
    base = {"archivo": nombre, "contrato_id": contrato.id, "contrato": contrato.codigo,
            "numero": meta.get("numero"), "periodo": f"{MESES[mes - 1]} {anio}"}
    existente = EstadoPago.query.filter_by(contrato_id=contrato.id, anio=anio, mes=mes).first()
    if existente:
        if existente.archivo_sha == sha:
            return {**base, "accion": "omitido", "ep_id": existente.id,
                    "mensaje": f"{nombre}: EP {contrato.codigo} {existente.periodo} ya estaba cargado (mismo archivo)."}
        mas_nuevo = bool(fecha_archivo and (not existente.archivo_fecha or fecha_archivo > existente.archivo_fecha))
        if solo_mas_nuevo:
            reemplazar = mas_nuevo and current_user.es_admin
        if not reemplazar:
            motivo = ("ya hay una versión igual o más reciente" if solo_mas_nuevo and not mas_nuevo
                      else "solo un administrador puede reemplazarlo" if solo_mas_nuevo
                      else "marca \"Reemplazar si existe\" para actualizarlo")
            return {**base, "accion": "omitido", "ep_id": existente.id,
                    "mensaje": f"{nombre}: ya existe el EP {contrato.codigo} {existente.periodo}; {motivo}."}
    carga = CargaTemporal(usuario_id=current_user.id, contrato_id=contrato.id, anio=anio, mes=mes,
                          archivo_nombre=nombre, archivo_datos=datos, reemplazar=bool(reemplazar))
    db.session.add(carga)
    db.session.flush()
    if revisar or r.advertencias:
        return {**base, "accion": "revisar", "url": url_for("estados.revisar", carga_id=carga.id),
                "mensaje": f"{nombre}: requiere revisar el mapeo de columnas antes de guardarse."}
    ep, error = _confirmar(carga, r)
    if error:
        db.session.delete(carga)
        return {**base, "accion": "error", "mensaje": f"{nombre}: {error}"}
    ep.archivo_fecha, ep.archivo_sha, ep.archivo_ruta = fecha_archivo, sha, ruta
    n = ep.alertas.filter_by(resuelta=False).count()
    crit = ep.alertas.filter_by(resuelta=False, severidad="critica").count()
    accion = "reemplazado" if existente else "creado"
    return {**base, "accion": accion, "ep_id": ep.id, "numero": ep.numero, "alertas": n, "criticas": crit,
            "mensaje": f"EP {contrato.codigo} {ep.periodo} {'actualizado' if existente else 'guardado'}: "
                       f"{n} alertas ({crit} críticas)."}


# ---------------- Carga desde .zip (se descomprime en el navegador) ----------------
@bp.route("/estados/subir/zip", methods=["GET"])
@login_required
def subir_zip():
    contratos = Contrato.query.filter_by(activo=True).order_by(Contrato.codigo).all()
    return render_template("estados/subir_zip.html", contratos=contratos)


def _fecha_iso(v):
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None) if v else None
    except ValueError:
        return None


@bp.route("/api/excel", methods=["POST"])
@login_required
def api_excel():
    f = request.files.get("archivo")
    if not f:
        return jsonify({"accion": "error", "mensaje": "Falta el archivo."}), 400
    lec = _leer(f.filename, f.read())
    if "error" in lec:
        return jsonify({"accion": "error", "archivo": f.filename, "mensaje": lec["error"]})
    try:
        res = procesar_excel(lec, contrato_sel=request.form.get("contrato_id"),
                             fecha_archivo=_fecha_iso(request.form.get("fecha")),
                             ruta=request.form.get("ruta"), solo_mas_nuevo=True, desde_zip=True)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        res = {"accion": "error", "archivo": f.filename, "mensaje": f"{f.filename}: error al guardar ({e})."}
    return jsonify(res)


def categoria_documento(ruta):
    """Clasifica un documento del zip: primero por su nombre, luego por la carpeta más cercana."""
    from .excel_parser import normalizar
    from .models import CATEGORIAS_DOC
    partes = [normalizar(p) for p in (ruta or "").split("/") if p]
    if not partes:
        return "otros"
    for texto in [partes[-1]] + list(reversed(partes[:-1])):
        texto = texto.replace(" ", "")
        for clave, _, _, palabras in CATEGORIAS_DOC:
            if clave in ("inicial", "otros") and texto == partes[-1].replace(" ", ""):
                continue  # "detalle" o "inicial" en el nombre de archivo no basta
            if any(p.replace(" ", "") in texto for p in palabras):
                return clave
    return "otros"


@bp.route("/api/documento", methods=["POST"])
@login_required
def api_documento():
    import hashlib
    from .models import Documento
    f = request.files.get("archivo")
    ruta = request.form.get("ruta") or (f.filename if f else "")
    eid = request.form.get("ep_id", type=int)
    ep = db.session.get(EstadoPago, eid) if eid else None
    if not f or not ep:
        return jsonify({"accion": "error", "mensaje": f"{ruta}: no se pudo asociar a un estado de pago."})
    datos = f.read()
    sha = hashlib.sha256(datos).hexdigest()
    if ep.documentos.filter_by(sha256=sha).first():
        return jsonify({"accion": "omitido", "mensaje": f"{ruta}: ya estaba guardado."})
    partes = ruta.split("/")
    from .documentos_texto import extraer_texto
    texto = extraer_texto(partes[-1], datos)
    doc = Documento(estado_pago_id=ep.id, nombre=partes[-1], ruta=ruta, texto=texto,
                    carpeta="/".join(partes[:-1]), categoria=categoria_documento(ruta), tamano=len(datos),
                    sha256=sha, fecha_archivo=_fecha_iso(request.form.get("fecha")), datos=datos,
                    subido_por_id=current_user.id)
    db.session.add(doc)
    _leer_boleta(ep, doc)
    db.session.commit()
    return jsonify({"accion": "creado", "mensaje": f"{ruta}: guardado en EP {ep.contrato.codigo} {ep.periodo}."})


def _leer_boleta(ep, doc):
    """Si el documento es la boleta de garantía y trae fecha de vencimiento, la registra en el contrato."""
    from .documentos_texto import detectar_vencimiento
    if doc.categoria != "boleta" or not doc.texto:
        return
    venc = detectar_vencimiento(doc.texto)
    c = ep.contrato
    if venc and (not c.boleta_vencimiento or (c.boleta_origen != "manual" and venc > c.boleta_vencimiento)):
        c.boleta_vencimiento, c.boleta_origen = venc, doc.nombre[:200]
        registrar("boleta_detectada", f"{c.codigo}: vence {venc:%d-%m-%Y} ({doc.nombre})")


def extraer_pendientes(ep):
    """Extrae el texto de documentos cargados antes de esta función."""
    from .documentos_texto import extraer_texto
    for d in ep.documentos.filter(_texto_nulo()).all():
        d.texto = extraer_texto(d.nombre, d.datos) or ""
        _leer_boleta(ep, d)


def _texto_nulo():
    from .models import Documento
    return Documento.texto.is_(None)


@bp.route("/api/carpeta", methods=["POST"])
@login_required
def api_carpeta():
    """Registra las carpetas del zip de un EP (incluidas las vacías) y re-analiza los EP cargados."""
    datos = request.get_json(silent=True) or {}
    ids = [int(i) for i in datos.get("ep_ids", []) if str(i).isdigit()]
    for eid in ids:
        ep = db.session.get(EstadoPago, eid)
        if ep:
            extraer_pendientes(ep)
            analizar(ep)
    db.session.commit()
    _avisar([int(i) for i in datos.get("nuevos", []) if str(i).isdigit()])
    return jsonify({"ok": True})


def _avisar(ids):
    """Correo con las alertas críticas de los EP recién cargados (si está configurado)."""
    try:
        from .correo import notificar_carga
        res = notificar_carga(ids)
        if res and not res[0]:
            print(f"[estados-de-pago] correo no enviado: {res[1]}")
    except Exception as e:
        print(f"[estados-de-pago] error al enviar correo: {e}")


@bp.route("/documentos/<int:did>")
@login_required
def documento(did):
    from .models import Documento
    d = db.get_or_404(Documento, did)
    return send_file(io.BytesIO(d.datos or b""), download_name=d.nombre, as_attachment=False)


@bp.route("/documentos/<int:did>/eliminar", methods=["POST"])
@admin_required
def documento_eliminar(did):
    from .models import Documento
    d = db.get_or_404(Documento, did)
    eid = d.estado_pago_id
    registrar("documento_eliminado", d.ruta or d.nombre)
    db.session.delete(d)
    db.session.flush()
    analizar(db.session.get(EstadoPago, eid))
    db.session.commit()
    return redirect(url_for("estados.detalle", eid=eid))


def _confirmar(carga, r):
    """Crea el EstadoPago a partir de una carga leída. Devuelve (ep, error)."""
    existente = EstadoPago.query.filter_by(contrato_id=carga.contrato_id, anio=carga.anio, mes=carga.mes).first()
    if existente:
        if not carga.reemplazar:
            return None, (f"ya existe un EP de {existente.periodo} para el contrato {existente.contrato.codigo}. "
                          f"Un administrador puede reemplazarlo marcando \"Reemplazar si existe\".")
        registrar("ep_reemplazado", f"{existente.contrato.codigo} {existente.periodo}")
        db.session.delete(existente)
        db.session.flush()

    meta = dict(r.meta)
    resumen = meta.pop("resumen", {})
    meta["total_excel"] = r.total_excel
    numero = meta.get("numero")
    ep = EstadoPago(contrato_id=carga.contrato_id, anio=carga.anio, mes=carga.mes, numero=numero,
                    estado="Recibido", archivo_nombre=carga.archivo_nombre, archivo_datos=carga.archivo_datos,
                    hoja=r.hoja, mapeo_json=json.dumps(r.mapeo_por_texto(), ensure_ascii=False),
                    resumen_json=json.dumps(resumen, ensure_ascii=False),
                    meta_json=json.dumps(meta, ensure_ascii=False, default=str),
                    total_excel_periodo=r.total_excel.get("monto_periodo"),
                    total_excel_acumulado=r.total_excel.get("monto_acumulado"),
                    subido_por_id=carga.usuario_id, fecha_estado=ahora())
    db.session.add(ep)
    db.session.flush()
    campos = [c for c, _ in CAMPOS]
    for i, f in enumerate(r.filas):
        p = Partida(estado_pago_id=ep.id, orden=i, fila_excel=f.get("fila_excel"), tipo_fila=f.get("tipo_fila"))
        for c in campos:
            setattr(p, c, f.get(c))
        db.session.add(p)
    db.session.flush()

    contrato = carga.contrato
    contrato.mapeo = r.mapeo_por_texto()
    if not contrato.monto_contrato and resumen.get("valor_contrato_vigente"):
        contrato.monto_contrato = resumen["valor_contrato_vigente"]
    analizar(ep)
    siguiente = ep.siguiente()
    if siguiente:
        analizar(siguiente)
    registrar("ep_cargado", f"{contrato.codigo} {ep.periodo} ({carga.archivo_nombre})")
    db.session.delete(carga)
    return ep, None


@bp.route("/estados/carga/<int:carga_id>", methods=["GET", "POST"])
@login_required
def revisar(carga_id):
    carga = db.get_or_404(CargaTemporal, carga_id)
    if carga.usuario_id != current_user.id and not current_user.es_admin:
        abort(403)
    accion = request.form.get("accion") if request.method == "POST" else None
    if accion == "descartar":
        db.session.delete(carga)
        db.session.commit()
        flash("Carga descartada.", "info")
        return _siguiente_pendiente()

    hoja = request.form.get("hoja") or None
    fila = request.form.get("fila_encabezado", type=int)
    mapeo = None
    if request.method == "POST":
        if request.form.get("anio", type=int):
            carga.anio = request.form.get("anio", type=int)
        if request.form.get("mes", type=int):
            carga.mes = request.form.get("mes", type=int)
        if current_user.es_admin:
            carga.reemplazar = bool(request.form.get("reemplazar"))
        hoja_cambio = hoja != request.form.get("hoja_previa") or fila != request.form.get("fila_previa", type=int)
        if not hoja_cambio:
            mapeo = {c: request.form.get(f"map_{c}", type=int) for c, _ in CAMPOS}
            mapeo = {c: i for c, i in mapeo.items() if i is not None and i >= 0}
    try:
        r = leer_excel(carga.archivo_datos, hoja=hoja, fila_encabezado=fila, mapeo=mapeo,
                       mapeo_preferido=None if mapeo else carga.contrato.mapeo)
    except Exception as e:
        flash(f"No se pudo leer el archivo: {e}", "danger")
        db.session.delete(carga)
        db.session.commit()
        return redirect(url_for("estados.subir"))

    if accion == "confirmar":
        ep, error = _confirmar(carga, r)
        if error:
            db.session.rollback()
            flash(error, "danger")
        else:
            db.session.commit()
            flash(f"EP {ep.contrato.codigo} {ep.periodo} guardado.", "success")
            return _siguiente_pendiente(ep)
    db.session.commit()
    return render_template("estados/revisar.html", carga=carga, r=r, campos=CAMPOS,
                           vista=r.filas[:25])


def _siguiente_pendiente(ep=None):
    pend = CargaTemporal.query.filter_by(usuario_id=current_user.id).order_by(CargaTemporal.creado).first()
    if pend:
        return redirect(url_for("estados.revisar", carga_id=pend.id))
    if ep:
        return redirect(url_for("estados.detalle", eid=ep.id))
    return redirect(url_for("estados.lista"))


# ---------------- Detalle y gestión ----------------
@bp.route("/estados/<int:eid>")
@login_required
def detalle(eid):
    ep = db.get_or_404(EstadoPago, eid)
    anterior = ep.anterior()
    previas = {}
    if anterior:
        previas = {p.clave: p for p in anterior.partidas.all()}
    orden = db.case((Alerta.severidad == "critica", 0), (Alerta.severidad == "advertencia", 1), else_=2)
    alertas = ep.alertas.order_by(Alerta.resuelta, orden, Alerta.id).all()
    items_con_alerta = {a.item for a in alertas if a.item and not a.resuelta}
    from .models import Documento, CATEGORIAS_DOC
    docs = (ep.documentos.with_entities(Documento.id, Documento.nombre, Documento.categoria, Documento.carpeta,
                                        Documento.tamano).order_by(Documento.categoria, Documento.nombre).all())
    presentes = {d.categoria for d in docs}
    checklist = [(nombre, clave in presentes, requerido) for clave, nombre, requerido, _ in CATEGORIAS_DOC
                 if requerido or clave in presentes]
    nombres_cat = {c: n for c, n, _, _ in CATEGORIAS_DOC}
    from .models import config_get, PLAZOS_FLUJO
    plazos = {**PLAZOS_FLUJO, **(config_get("plazos_flujo") or {})}
    return render_template("estados/detalle.html", ep=ep, anterior=anterior, siguiente=ep.siguiente(),
                           transiciones=transiciones_permitidas(ep), historial=ep.historial.all(),
                           usuarios=Usuario.query.filter_by(activo=True).order_by(Usuario.nombre).all(),
                           plazo_estado=plazos.get(ep.estado),
                           docs=docs, checklist=checklist, nombres_cat=nombres_cat,
                           partidas=ep.partidas.all(), previas=previas, alertas=alertas,
                           items_con_alerta=items_con_alerta, ff=_fisico(ep))


@bp.route("/estados/<int:eid>/editar", methods=["POST"])
@admin_required
def editar(eid):
    ep = db.get_or_404(EstadoPago, eid)
    anio = request.form.get("anio", type=int) or ep.anio
    mes = request.form.get("mes", type=int) or ep.mes
    if (anio, mes) != (ep.anio, ep.mes):
        if EstadoPago.query.filter_by(contrato_id=ep.contrato_id, anio=anio, mes=mes).first():
            flash("Ya existe un EP para ese período en este contrato.", "danger")
            return redirect(url_for("estados.detalle", eid=eid))
    cambio_periodo = (anio, mes) != (ep.anio, ep.mes)
    ep.anio, ep.mes = anio, mes
    ep.numero = request.form.get("numero", type=int)
    estado = request.form.get("estado")
    if estado in ESTADOS_EP and estado != ep.estado:
        cambiar_estado(ep, estado, "Cambio manual del administrador")
    ep.observaciones = request.form.get("observaciones", "")
    registrar("ep_editado", f"{ep.contrato.codigo} {ep.periodo} estado={ep.estado}")
    db.session.flush()
    if cambio_periodo:
        from .analisis import reanalizar_contrato
        reanalizar_contrato(ep.contrato)
    else:
        analizar(ep)
    db.session.commit()
    flash("Estado de pago actualizado.", "success")
    return redirect(url_for("estados.detalle", eid=eid))


def cambiar_estado(ep, nuevo, comentario=""):
    db.session.add(HistorialEstado(estado_pago_id=ep.id, desde=ep.estado, hasta=nuevo, comentario=comentario,
                                   usuario_id=current_user.id))
    ep.estado, ep.fecha_estado = nuevo, ahora()
    registrar("ep_estado", f"{ep.contrato.codigo} {ep.periodo}: {nuevo}" + (f" ({comentario})" if comentario else ""))


def _fisico(ep):
    from .analisis import fisico_financiero, UMBRAL_FISICO_PP
    filas = fisico_financiero(ep.partidas.all())
    comparables = [f for f in filas if f["brecha"] is not None]
    comparables.sort(key=lambda f: -abs(f["brecha"]))
    val = sum(f["valorizado"] or 0 for f in comparables)
    fin = sum(f["p"].monto_acumulado or 0 for f in comparables)
    return {"filas": comparables, "umbral": UMBRAL_FISICO_PP, "valorizado": val, "financiero": fin,
            "con_brecha": sum(1 for f in comparables if abs(f["brecha"]) >= UMBRAL_FISICO_PP),
            "sin_cantidades": len(filas) - len(comparables)}


def transiciones_permitidas(ep):
    return [destino for destino, solo_admin in FLUJO.get(ep.estado, [])
            if current_user.es_admin or not solo_admin]


@bp.route("/estados/<int:eid>/flujo", methods=["POST"])
@login_required
def flujo(eid):
    ep = db.get_or_404(EstadoPago, eid)
    nuevo = request.form.get("estado")
    comentario = (request.form.get("comentario") or "").strip()
    if nuevo not in transiciones_permitidas(ep):
        flash("Ese cambio de estado no está permitido para tu perfil.", "danger")
    elif nuevo == "Observado" and not comentario:
        flash("Indica qué se observa en el comentario.", "warning")
    else:
        cambiar_estado(ep, nuevo, comentario)
        db.session.commit()
        flash(f"EP {ep.periodo}: ahora está \"{nuevo}\".", "success")
    return redirect(url_for("estados.detalle", eid=eid))


@bp.route("/estados/<int:eid>/responsable", methods=["POST"])
@admin_required
def asignar_responsable(eid):
    ep = db.get_or_404(EstadoPago, eid)
    uid = request.form.get("responsable_id", type=int)
    ep.responsable_id = uid or None
    registrar("ep_responsable", f"{ep.contrato.codigo} {ep.periodo}: {ep.responsable.email if ep.responsable else '—'}")
    db.session.commit()
    flash("Responsable asignado.", "success")
    return redirect(url_for("estados.detalle", eid=eid))


@bp.route("/estados/<int:eid>/reanalizar", methods=["POST"])
@admin_required
def reanalizar(eid):
    ep = db.get_or_404(EstadoPago, eid)
    extraer_pendientes(ep)
    analizar(ep)
    db.session.commit()
    flash("Análisis actualizado.", "success")
    return redirect(url_for("estados.detalle", eid=eid))


@bp.route("/estados/<int:eid>/eliminar", methods=["POST"])
@admin_required
def eliminar(eid):
    ep = db.get_or_404(EstadoPago, eid)
    siguiente = ep.siguiente()
    registrar("ep_eliminado", f"{ep.contrato.codigo} {ep.periodo}")
    db.session.delete(ep)
    db.session.flush()
    if siguiente:
        analizar(siguiente)
    db.session.commit()
    flash("Estado de pago eliminado.", "success")
    return redirect(url_for("estados.lista"))


@bp.route("/estados/<int:eid>/archivo")
@login_required
def archivo(eid):
    ep = db.get_or_404(EstadoPago, eid)
    if not ep.archivo_datos:
        abort(404)
    return send_file(io.BytesIO(ep.archivo_datos), download_name=ep.archivo_nombre or "estado_pago.xlsx",
                     as_attachment=True)


# ---------------- Alertas ----------------
@bp.route("/alertas")
@login_required
def alertas():
    q = Alerta.query.join(EstadoPago).join(Contrato)
    sev = request.args.get("severidad")
    ver = request.args.get("ver", "abiertas")
    cid = request.args.get("contrato", type=int)
    tipo = request.args.get("tipo")
    if sev:
        q = q.filter(Alerta.severidad == sev)
    if tipo:
        q = q.filter(Alerta.tipo == tipo)
    if ver == "abiertas":
        q = q.filter(Alerta.resuelta.is_(False))
    elif ver == "resueltas":
        q = q.filter(Alerta.resuelta.is_(True))
    if cid:
        q = q.filter(EstadoPago.contrato_id == cid)
    orden = db.case((Alerta.severidad == "critica", 0), (Alerta.severidad == "advertencia", 1), else_=2)
    lista = q.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc(), orden, Alerta.id).limit(1000).all()
    return render_template("estados/alertas.html", alertas=lista, f_sev=sev, f_ver=ver, f_contrato=cid, f_tipo=tipo,
                           contratos=Contrato.query.order_by(Contrato.codigo).all())


@bp.route("/alertas/<int:aid>/resolver", methods=["POST"])
@admin_required
def resolver_alerta(aid):
    a = db.get_or_404(Alerta, aid)
    if request.form.get("reabrir"):
        a.resuelta, a.resuelta_por_id = False, None
        registrar("alerta_reabierta", f"#{a.id}")
    else:
        a.resuelta = True
        a.resuelta_por_id = current_user.id
        a.comentario = request.form.get("comentario", "")
        registrar("alerta_resuelta", f"#{a.id} {a.comentario}")
    db.session.commit()
    volver = request.form.get("volver") or ""
    if not volver.startswith("/") or volver.startswith("//"):
        volver = url_for("estados.detalle", eid=a.estado_pago_id)
    return redirect(volver)
