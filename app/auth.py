import time

from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from flask_login import login_user, logout_user, login_required, current_user

from .models import db, Usuario, ahora
from .utils import registrar

bp = Blueprint("auth", __name__)

# Freno simple a intentos fallidos (por instancia)
_intentos = {}


def validar_password(pw):
    if len(pw or "") < 8:
        return "La contraseña debe tener al menos 8 caracteres."
    if not any(c.isdigit() for c in pw) or not any(c.isalpha() for c in pw):
        return "La contraseña debe combinar letras y números."
    return None


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("reportes.dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        clave = f"{request.remote_addr}|{email}"
        fallos = [t for t in _intentos.get(clave, []) if time.time() - t < 900]
        if len(fallos) >= 8:
            flash("Demasiados intentos fallidos. Espera 15 minutos e inténtalo de nuevo.", "danger")
            return render_template("auth/login.html", email=email), 429
        u = Usuario.query.filter_by(email=email).first()
        if u and u.activo and u.check_password(request.form.get("password", "")):
            _intentos.pop(clave, None)
            session.clear()
            login_user(u, remember=bool(request.form.get("recordar")))
            u.ultimo_acceso = ahora()
            registrar("login", email)
            db.session.commit()
            destino = request.args.get("next")
            if not destino or not destino.startswith("/") or destino.startswith("//"):
                destino = url_for("reportes.dashboard")
            return redirect(destino)
        fallos.append(time.time())
        _intentos[clave] = fallos
        flash("Usuario o contraseña incorrectos, o usuario inactivo.", "danger")
        return render_template("auth/login.html", email=email), 401
    return render_template("auth/login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/perfil", methods=["GET", "POST"])
@login_required
def perfil():
    if request.method == "POST":
        current_user.nombre = request.form.get("nombre", "").strip() or current_user.nombre
        current_user.cargo = request.form.get("cargo", "").strip()
        current_user.telefono = request.form.get("telefono", "").strip()
        registrar("perfil_actualizado", current_user.email)
        db.session.commit()
        flash("Perfil actualizado.", "success")
        return redirect(url_for("auth.perfil"))
    return render_template("auth/perfil.html")


@bp.route("/perfil/password", methods=["GET", "POST"])
@login_required
def cambiar_password():
    if request.method == "POST":
        actual = request.form.get("actual", "")
        nueva = request.form.get("nueva", "")
        if not current_user.check_password(actual):
            flash("La contraseña actual no es correcta.", "danger")
        elif nueva != request.form.get("confirmar", ""):
            flash("La nueva contraseña y su confirmación no coinciden.", "danger")
        elif nueva == actual:
            flash("La nueva contraseña debe ser distinta de la actual.", "danger")
        elif (error := validar_password(nueva)):
            flash(error, "danger")
        else:
            current_user.set_password(nueva)
            current_user.debe_cambiar_password = False
            registrar("password_cambiada", current_user.email)
            db.session.commit()
            flash("Contraseña actualizada.", "success")
            return redirect(url_for("reportes.dashboard"))
    return render_template("auth/password.html")
