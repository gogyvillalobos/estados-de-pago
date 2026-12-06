import secrets
import string

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import current_user

from .models import db, Usuario, Bitacora
from .utils import admin_required, registrar
from .auth import validar_password

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _password_temporal():
    alfabeto = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alfabeto) for _ in range(10))
        if not validar_password(pw):
            return pw


@bp.route("/usuarios")
@admin_required
def usuarios():
    lista = Usuario.query.order_by(Usuario.activo.desc(), Usuario.nombre).all()
    return render_template("admin/usuarios.html", usuarios=lista)


def _guardar_usuario(u, nuevo):
    email = (request.form.get("email") or "").strip().lower()
    nombre = (request.form.get("nombre") or "").strip()
    rol = request.form.get("rol", "usuario")
    if not email or " " in email or not nombre:
        flash("Nombre y usuario (o correo, sin espacios) son obligatorios.", "danger")
        return False
    if rol not in ("admin", "usuario"):
        rol = "usuario"
    otro = Usuario.query.filter_by(email=email).first()
    if otro and otro.id != u.id:
        flash("Ya existe un usuario con ese correo.", "danger")
        return False
    activo = bool(request.form.get("activo")) if not nuevo else True
    if u.id == current_user.id and (rol != "admin" or not activo):
        flash("No puedes quitarte el perfil administrador ni desactivarte a ti mismo.", "danger")
        return False
    u.email, u.nombre, u.rol, u.activo = email, nombre, rol, activo
    u.cargo = (request.form.get("cargo") or "").strip()
    u.telefono = (request.form.get("telefono") or "").strip()
    return True


@bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@admin_required
def usuario_nuevo():
    u = Usuario(rol="usuario", activo=True)
    if request.method == "POST":
        if _guardar_usuario(u, nuevo=True):
            pw = request.form.get("password") or ""
            temporal = not pw
            if temporal:
                pw = _password_temporal()
            elif (error := validar_password(pw)):
                flash(error, "danger")
                return render_template("admin/usuario_form.html", u=u, nuevo=True)
            u.set_password(pw)
            u.debe_cambiar_password = True
            db.session.add(u)
            registrar("usuario_creado", f"{u.email} ({u.rol})")
            db.session.commit()
            msg = f"Usuario {u.email} creado."
            if temporal:
                msg += f" Contraseña temporal: {pw} (se le pedirá cambiarla al ingresar)."
            flash(msg, "success")
            return redirect(url_for("admin.usuarios"))
    return render_template("admin/usuario_form.html", u=u, nuevo=True)


@bp.route("/usuarios/<int:uid>", methods=["GET", "POST"])
@admin_required
def usuario_editar(uid):
    u = db.get_or_404(Usuario, uid)
    if request.method == "POST":
        if _guardar_usuario(u, nuevo=False):
            registrar("usuario_editado", f"{u.email} ({u.rol}, activo={u.activo})")
            db.session.commit()
            flash("Usuario actualizado.", "success")
            return redirect(url_for("admin.usuarios"))
    return render_template("admin/usuario_form.html", u=u, nuevo=False)


@bp.route("/usuarios/<int:uid>/password", methods=["POST"])
@admin_required
def usuario_reset_password(uid):
    u = db.get_or_404(Usuario, uid)
    pw = request.form.get("password") or ""
    temporal = not pw
    if temporal:
        pw = _password_temporal()
    elif (error := validar_password(pw)):
        flash(error, "danger")
        return redirect(url_for("admin.usuario_editar", uid=uid))
    u.set_password(pw)
    u.debe_cambiar_password = True
    registrar("password_restablecida", u.email)
    db.session.commit()
    msg = f"Contraseña de {u.email} restablecida."
    if temporal:
        msg += f" Contraseña temporal: {pw}"
    flash(msg + " Deberá cambiarla al ingresar.", "success")
    return redirect(url_for("admin.usuario_editar", uid=uid))


@bp.route("/usuarios/<int:uid>/eliminar", methods=["POST"])
@admin_required
def usuario_eliminar(uid):
    u = db.get_or_404(Usuario, uid)
    if u.id == current_user.id:
        flash("No puedes eliminar tu propio usuario.", "danger")
        return redirect(url_for("admin.usuarios"))
    # Se desactiva en lugar de borrar, para conservar la trazabilidad de lo que cargó
    u.activo = False
    registrar("usuario_desactivado", u.email)
    db.session.commit()
    flash(f"Usuario {u.email} desactivado.", "success")
    return redirect(url_for("admin.usuarios"))


@bp.route("/bitacora")
@admin_required
def bitacora():
    pagina = request.args.get("page", 1, type=int)
    q = Bitacora.query.order_by(Bitacora.fecha.desc()).paginate(page=pagina, per_page=50)
    return render_template("admin/bitacora.html", q=q)
