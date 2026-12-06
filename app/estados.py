import io
import json
from datetime import datetime

from flask import (Blueprint, render_template, request, redirect, url_for, flash, send_file, abort)
from flask_login import login_required, current_user

from .models import db, Contrato, EstadoPago, Partida, Alerta, CargaTemporal, ESTADOS_EP, MESES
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
    anios = sorted({a for (a,) in db.session.query(EstadoPago.anio).distinct()}, reverse=True)
    pendientes = CargaTemporal.query.filter_by(usuario_id=current_user.id).order_by(CargaTemporal.creado).all()
    return render_template("estados/lista.html", estados=estados, contratos=Contrato.query.order_by(Contrato.codigo).all(),
                           anios=anios, f_contrato=cid, f_anio=anio, f_estado=estado, pendientes=pendientes)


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
    cid = request.form.get("contrato_id")
    anio_form = request.form.get("anio", type=int)
    mes_form = request.form.get("mes", type=int)
    revisar = bool(request.form.get("revisar"))
    reemplazar = bool(request.form.get("reemplazar")) and current_user.es_admin
    if len(archivos) > 1 and (anio_form or mes_form):
        flash("Con varios archivos a la vez, el año y mes se detectan desde cada archivo.", "info")
        anio_form = mes_form = None

    lecturas = []
    for f in archivos:
        nombre = f.filename
        if not nombre.lower().endswith(EXT_PERMITIDAS):
            flash(f"{nombre}: formato no admitido (usa .xlsx o .xlsm).", "danger")
            continue
        datos = f.read()
        try:
            r = leer_excel(datos)
        except Exception as e:  # archivo corrupto o no es Excel
            flash(f"{nombre}: no se pudo leer el archivo ({e}).", "danger")
            continue
        lecturas.append((nombre, datos, r))

    # Guardar en orden cronológico para que cada mes se compare con el anterior
    lecturas.sort(key=lambda x: (anio_form or x[2].meta.get("anio") or 0, mes_form or x[2].meta.get("mes") or 0))
    por_revisar, guardados = [], []
    for nombre, datos, r in lecturas:
        meta = r.meta
        if cid and cid != "auto":
            contrato = db.session.get(Contrato, int(cid))
        else:
            contrato = _contrato_desde_meta(meta)
        anio = anio_form or meta.get("anio")
        mes = mes_form or meta.get("mes")
        if not contrato or not anio or not mes:
            faltan = [n for n, v in (("contrato", contrato), ("año", anio), ("mes", mes)) if not v]
            flash(f"{nombre}: no se pudo detectar {', '.join(faltan)}. Indícalo en el formulario.", "warning")
            continue
        carga = CargaTemporal(usuario_id=current_user.id, contrato_id=contrato.id, anio=anio, mes=mes,
                              archivo_nombre=nombre, archivo_datos=datos, reemplazar=reemplazar)
        db.session.add(carga)
        db.session.flush()
        if revisar or r.advertencias:
            por_revisar.append(carga)
            continue
        ep, error = _confirmar(carga, r)
        if error:
            flash(f"{nombre}: {error}", "danger")
            db.session.delete(carga)
        else:
            guardados.append(ep)
    db.session.commit()

    for ep in guardados:
        n = ep.alertas.filter_by(resuelta=False).count()
        crit = ep.alertas.filter_by(resuelta=False, severidad="critica").count()
        flash(f"EP {ep.contrato.codigo} {ep.periodo} guardado: {n} alertas ({crit} críticas).",
              "warning" if crit else "success")
    if por_revisar:
        flash(f"{len(por_revisar)} archivo(s) requieren revisar el mapeo de columnas antes de guardarse.", "info")
        return redirect(url_for("estados.revisar", carga_id=por_revisar[0].id))
    if len(guardados) == 1:
        return redirect(url_for("estados.detalle", eid=guardados[0].id))
    return redirect(url_for("estados.lista"))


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
                    subido_por_id=carga.usuario_id)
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
    return render_template("estados/detalle.html", ep=ep, anterior=anterior, siguiente=ep.siguiente(),
                           partidas=ep.partidas.all(), previas=previas, alertas=alertas,
                           items_con_alerta=items_con_alerta)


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
    if estado in ESTADOS_EP:
        ep.estado = estado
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


@bp.route("/estados/<int:eid>/reanalizar", methods=["POST"])
@admin_required
def reanalizar(eid):
    ep = db.get_or_404(EstadoPago, eid)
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
    if sev:
        q = q.filter(Alerta.severidad == sev)
    if ver == "abiertas":
        q = q.filter(Alerta.resuelta.is_(False))
    elif ver == "resueltas":
        q = q.filter(Alerta.resuelta.is_(True))
    if cid:
        q = q.filter(EstadoPago.contrato_id == cid)
    orden = db.case((Alerta.severidad == "critica", 0), (Alerta.severidad == "advertencia", 1), else_=2)
    lista = q.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc(), orden, Alerta.id).limit(1000).all()
    return render_template("estados/alertas.html", alertas=lista, f_sev=sev, f_ver=ver, f_contrato=cid,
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
