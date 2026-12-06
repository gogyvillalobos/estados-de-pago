from datetime import datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required

from .models import db, Contrato, CargaTemporal
from .utils import admin_required, registrar
from .excel_parser import a_numero

bp = Blueprint("contratos", __name__, url_prefix="/contratos")


@bp.route("/")
@login_required
def lista():
    contratos = Contrato.query.order_by(Contrato.activo.desc(), Contrato.codigo).all()
    return render_template("contratos/lista.html", contratos=contratos)


def _fecha(v):
    try:
        return datetime.strptime(v, "%Y-%m-%d").date() if v else None
    except ValueError:
        return None


def _guardar(c):
    codigo = (request.form.get("codigo") or "").strip()
    nombre = (request.form.get("nombre") or "").strip()
    if not codigo or not nombre:
        flash("Código y nombre son obligatorios.", "danger")
        return False
    otro = Contrato.query.filter_by(codigo=codigo).first()
    if otro and otro.id != c.id:
        flash("Ya existe un contrato con ese código.", "danger")
        return False
    c.codigo, c.nombre = codigo, nombre
    c.mandante = (request.form.get("mandante") or "").strip()
    c.contratista = (request.form.get("contratista") or "").strip()
    c.moneda = (request.form.get("moneda") or "CLP").strip()
    c.monto_contrato = a_numero(request.form.get("monto_contrato"))
    c.fecha_inicio = _fecha(request.form.get("fecha_inicio"))
    c.fecha_termino = _fecha(request.form.get("fecha_termino"))
    c.activo = bool(request.form.get("activo")) if c.id else True
    c.notas = request.form.get("notas") or ""
    c.boleta_numero = (request.form.get("boleta_numero") or "").strip() or None
    c.boleta_monto = a_numero(request.form.get("boleta_monto"))
    venc = _fecha(request.form.get("boleta_vencimiento"))
    if venc != c.boleta_vencimiento:
        c.boleta_origen = "manual" if venc else None
    c.boleta_vencimiento = venc
    return True


@bp.route("/nuevo", methods=["GET", "POST"])
@admin_required
def nuevo():
    c = Contrato(moneda="CLP", activo=True)
    if request.method == "POST" and _guardar(c):
        db.session.add(c)
        registrar("contrato_creado", c.codigo)
        db.session.commit()
        flash("Contrato creado.", "success")
        return redirect(url_for("reportes.contrato", cid=c.id))
    return render_template("contratos/form.html", c=c)


@bp.route("/<int:cid>/editar", methods=["GET", "POST"])
@admin_required
def editar(cid):
    c = db.get_or_404(Contrato, cid)
    if request.method == "POST" and _guardar(c):
        registrar("contrato_editado", c.codigo)
        eps = c.estados_ordenados()
        if eps:  # la boleta y el plazo se controlan en el último EP
            from .analisis import analizar
            analizar(eps[-1])
        db.session.commit()
        flash("Contrato actualizado.", "success")
        return redirect(url_for("reportes.contrato", cid=c.id))
    return render_template("contratos/form.html", c=c)


@bp.route("/<int:cid>/eliminar", methods=["POST"])
@admin_required
def eliminar(cid):
    c = db.get_or_404(Contrato, cid)
    if request.form.get("confirmar") != c.codigo:
        flash("Para eliminar escribe el código del contrato exactamente.", "danger")
        return redirect(url_for("contratos.editar", cid=cid))
    registrar("contrato_eliminado", f"{c.codigo} con {c.estados.count()} EP")
    CargaTemporal.query.filter_by(contrato_id=c.id).delete()
    db.session.delete(c)
    db.session.commit()
    flash("Contrato y sus estados de pago eliminados.", "success")
    return redirect(url_for("contratos.lista"))


@bp.route("/<int:cid>/componentes", methods=["POST"])
@admin_required
def componentes(cid):
    import json
    c = db.get_or_404(Contrato, cid)
    from .gestion import componentes as calc
    autos = {x["clave"]: x["auto"] for x in calc(c, c.estados_ordenados())}
    nombres = {}
    for k, v in request.form.items():
        if k.startswith("n_") and v.strip() and v.strip() != autos.get(k[2:]):
            nombres[k[2:]] = v.strip()[:120]
    c.componentes_json = json.dumps(nombres, ensure_ascii=False)
    registrar("componentes_renombrados", c.codigo)
    db.session.commit()
    flash("Nombres de componentes guardados.", "success")
    return redirect(url_for("reportes.contrato", cid=c.id))


@bp.route("/<int:cid>/programa/plantilla")
@admin_required
def programa_plantilla(cid):
    import io
    from flask import send_file
    from .gestion import plantilla_programa
    c = db.get_or_404(Contrato, cid)
    return send_file(io.BytesIO(plantilla_programa(c, c.estados_ordenados())), as_attachment=True,
                     download_name=f"Programa_{c.codigo}.xlsx")


@bp.route("/<int:cid>/programa", methods=["POST"])
@admin_required
def programa(cid):
    import json
    from .gestion import leer_programa
    from .utils import fmt_money
    c = db.get_or_404(Contrato, cid)
    if request.form.get("borrar"):
        c.programa_json = None
        registrar("programa_eliminado", c.codigo)
        db.session.commit()
        flash("Programa de pagos quitado.", "info")
        return redirect(url_for("reportes.contrato", cid=c.id))
    f = request.files.get("archivo")
    try:
        prog = leer_programa(f.read()) if f else {}
    except Exception as e:
        prog = {}
        flash(f"No se pudo leer el archivo: {e}", "danger")
    if not prog:
        flash("No encontré la columna Mes y el monto programado. Usa la plantilla.", "danger")
        return redirect(url_for("reportes.contrato", cid=c.id))
    c.programa_json = json.dumps(prog)
    registrar("programa_cargado", f"{c.codigo}: {len(prog)} meses")
    db.session.commit()
    flash(f"Programa cargado: {len(prog)} meses, total {fmt_money(sum(prog.values()))}.", "success")
    return redirect(url_for("reportes.contrato", cid=c.id))
