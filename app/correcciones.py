"""Corrección manual de cifras de un EP (solo administradores) y exportación del Excel corregido."""
import io
import json
import re
import zipfile

from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file, abort
from flask_login import current_user
from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import PatternFill, Font

from .models import db, EstadoPago, Partida, Correccion, Contrato
from .excel_parser import CAMPOS, CAMPOS_TEXTO, a_numero, leer_excel, normalizar, ETIQUETAS_CARATULA, ETIQUETAS_TXT
from .analisis import analizar
from .utils import admin_required, registrar, fmt_num

bp = Blueprint("correcciones", __name__)

EDITABLES = ["item", "descripcion", "unidad", "cant_contrato", "precio_unitario", "monto_contrato",
             "cant_anterior", "cant_periodo", "cant_acumulada", "monto_anterior", "monto_periodo", "monto_acumulado"]
NOMBRES = dict(CAMPOS)
AMARILLO = PatternFill("solid", fgColor="FFF2A8")


def _txt(v):
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        if float(v).is_integer():
            return fmt_num(v, 0)
        return fmt_num(v, 4).rstrip("0").rstrip(",")
    return str(v)


def _distinto(a, b):
    if a is None and b is None:
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) > 1e-6
    return (a if a is not None else "") != (b if b is not None else "")


@bp.route("/estados/<int:eid>/corregir", methods=["GET", "POST"])
@admin_required
def corregir(eid):
    ep = db.get_or_404(EstadoPago, eid)
    if request.method == "POST":
        motivo = (request.form.get("motivo") or "").strip()
        if not motivo:
            flash("Indica el motivo de la corrección.", "danger")
            return redirect(url_for("correcciones.corregir", eid=eid))
        partidas = {p.id: p for p in ep.partidas.all()}
        cambios = 0
        for clave, valor in request.form.items():
            m = re.fullmatch(r"p_(\d+)_(\w+)", clave)
            if not m or m.group(2) not in EDITABLES:
                continue
            p = partidas.get(int(m.group(1)))
            if not p:
                continue
            campo = m.group(2)
            nuevo = valor.strip() or None if campo in CAMPOS_TEXTO else a_numero(valor)
            if campo not in CAMPOS_TEXTO and valor.strip() and nuevo is None:
                flash(f"Valor no numérico en {p.item or p.descripcion} · {NOMBRES[campo]}: «{valor}». No se guardó.", "warning")
                continue
            antes = getattr(p, campo)
            if _distinto(antes, nuevo):
                db.session.add(Correccion(estado_pago_id=ep.id, partida_id=p.id, fila_excel=p.fila_excel,
                                          item=p.item or (p.descripcion or "")[:60], campo=campo,
                                          valor_anterior=_txt(antes), valor_nuevo=_txt(nuevo), motivo=motivo,
                                          usuario_id=current_user.id))
                setattr(p, campo, nuevo)
                cambios += 1
        resumen = ep.resumen
        for clave, _ in ETIQUETAS_CARATULA:
            if f"r_{clave}" not in request.form:
                continue
            valor = request.form[f"r_{clave}"]
            nuevo = a_numero(valor)
            antes = resumen.get(clave)
            if _distinto(antes, nuevo):
                db.session.add(Correccion(estado_pago_id=ep.id, campo="caratula:" + clave,
                                          item=ETIQUETAS_TXT.get(clave, clave), valor_anterior=_txt(antes),
                                          valor_nuevo=_txt(nuevo), motivo=motivo, usuario_id=current_user.id))
                if nuevo is None:
                    resumen.pop(clave, None)
                else:
                    resumen[clave] = nuevo
                cambios += 1
        if not cambios:
            flash("No había cambios que guardar.", "info")
            return redirect(url_for("correcciones.corregir", eid=eid))
        ep.resumen_json = json.dumps(resumen, ensure_ascii=False)
        db.session.flush()
        analizar(ep)
        sig = ep.siguiente()
        if sig:
            analizar(sig)
        registrar("ep_corregido", f"{ep.contrato.codigo} {ep.periodo}: {cambios} valor(es). {motivo}")
        db.session.commit()
        n = ep.alertas.filter_by(resuelta=False).count()
        flash(f"{cambios} valor(es) corregido(s). Se recalcularon las alertas ({n} abiertas).", "success")
        return redirect(url_for("estados.detalle", eid=eid))
    return render_template("estados/corregir.html", ep=ep, partidas=ep.partidas.all(), editables=EDITABLES,
                           nombres=NOMBRES, textos=CAMPOS_TEXTO, etiquetas=ETIQUETAS_CARATULA,
                           nombres_caratula=ETIQUETAS_TXT, txt=_txt,
                           correcciones=ep.correcciones.order_by(Correccion.id.desc()).all())


# ---------------- Exportar el Excel original con las correcciones ----------------
def _celda_escribible(ws, fila, col):
    c = ws.cell(row=fila, column=col)
    if c.__class__.__name__ == "MergedCell":
        for rango in ws.merged_cells.ranges:
            if c.coordinate in rango:
                return ws.cell(row=rango.min_row, column=rango.min_col)
    return c


def _marcar(c, valor, nota):
    era_formula = isinstance(c.value, str) and c.value.startswith("=")
    c.value = valor
    c.fill = AMARILLO
    c.comment = Comment(nota + (" (la celda tenía una fórmula)" if era_formula else ""), "Plataforma EP")


def _ultima_correccion(ep):
    ult = {}
    for k in ep.correcciones.order_by(Correccion.id).all():
        ult[(k.partida_id, k.campo)] = k
    return ult


def excel_corregido(ep):
    """Bytes del Excel original con las celdas corregidas (marcadas en amarillo) y una hoja 'Correcciones'."""
    if not ep.archivo_datos:
        return None
    correcciones = ep.correcciones.order_by(Correccion.id).all()
    if not correcciones:
        return ep.archivo_datos
    wb = load_workbook(io.BytesIO(ep.archivo_datos))
    # Columnas de cada campo según la lectura original
    try:
        lectura = leer_excel(ep.archivo_datos, hoja=ep.hoja,
                             mapeo_preferido=json.loads(ep.mapeo_json) if ep.mapeo_json else None)
        mapeo, hoja = lectura.mapeo, lectura.hoja
    except Exception:
        mapeo, hoja = {}, ep.hoja
    ws = wb[hoja] if hoja in wb.sheetnames else None
    partidas = {p.id: p for p in ep.partidas.all()}
    no_ubicadas = []
    for (pid, campo), k in _ultima_correccion(ep).items():
        nota = f"Corregido el {k.fecha:%d-%m-%Y} por {k.usuario.nombre if k.usuario else ''}. Antes: {k.valor_anterior or '(vacío)'}. Motivo: {k.motivo or ''}"
        if pid is not None:
            p = partidas.get(pid)
            if p is None or ws is None or campo not in mapeo or not p.fila_excel:
                no_ubicadas.append(k)
                continue
            _marcar(_celda_escribible(ws, p.fila_excel, mapeo[campo] + 1), getattr(p, campo), nota)
        else:
            clave = campo.split(":", 1)[1]
            if not _escribir_caratula(wb, clave, ep.resumen.get(clave), nota):
                no_ubicadas.append(k)
    hc = wb.create_sheet("Correcciones")
    hc.append(["Fecha", "Usuario", "Ítem / concepto", "Campo", "Valor original", "Valor corregido", "Motivo", "Ubicada en el Excel"])
    for c in hc[1]:
        c.font = Font(bold=True)
    for k in correcciones:
        campo = NOMBRES.get(k.campo) or ETIQUETAS_TXT.get(k.campo.split(":", 1)[-1], k.campo)
        hc.append([k.fecha.strftime("%d-%m-%Y %H:%M"), k.usuario.nombre if k.usuario else "", k.item, campo,
                   k.valor_anterior, k.valor_nuevo, k.motivo, "No" if k in no_ubicadas else "Sí"])
    for col, ancho in zip("ABCDEFGH", (17, 20, 40, 26, 18, 18, 45, 12)):
        hc.column_dimensions[col].width = ancho
    try:  # que Excel recalcule las fórmulas al abrir el archivo
        from openpyxl.workbook.properties import CalcProperties
        wb.calculation = wb.calculation or CalcProperties()
        wb.calculation.fullCalcOnLoad = True
    except Exception:
        pass
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _escribir_caratula(wb, clave, valor, nota):
    patron = dict(ETIQUETAS_CARATULA).get(clave)
    hojas = [ws for ws in wb.worksheets if "caratula" in normalizar(ws.title)]
    if not patron or not hojas:
        return False
    ws = hojas[0]
    for fila in ws.iter_rows(max_row=300):
        textos = [c for c in fila if isinstance(c.value, str) and c.value.strip() and not c.value.startswith("=")]
        if not textos or not re.search(patron, normalizar(textos[0].value)):
            continue
        numericas = [c for c in fila[textos[0].column:] if isinstance(c.value, (int, float))
                     or (isinstance(c.value, str) and c.value.startswith("="))]
        if numericas:
            _marcar(_celda_escribible(ws, numericas[-1].row, numericas[-1].column), valor, nota)
            return True
    return False


def _nombre_corregido(ep):
    base = (ep.archivo_nombre or f"EP_{ep.contrato.codigo}_{ep.anio}_{ep.mes:02d}.xlsx").rsplit(".", 1)[0]
    return f"{base} (corregido).xlsx" if ep.correcciones.count() else f"{base}.xlsx"


@bp.route("/estados/<int:eid>/excel-corregido")
@admin_required
def exportar(eid):
    ep = db.get_or_404(EstadoPago, eid)
    datos = excel_corregido(ep)
    if datos is None:
        abort(404)
    return send_file(io.BytesIO(datos), download_name=_nombre_corregido(ep), as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/contratos/<int:cid>/excel-corregidos.zip")
@admin_required
def exportar_contrato(cid):
    c = db.get_or_404(Contrato, cid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for ep in c.estados_ordenados():
            datos = excel_corregido(ep)
            if datos:
                z.writestr(f"{ep.anio}-{ep.mes:02d} EP {ep.numero or ''}/{_nombre_corregido(ep)}".replace("  ", " "), datos)
    buf.seek(0)
    return send_file(buf, download_name=f"EP_{c.codigo}_excel.zip", as_attachment=True, mimetype="application/zip")
