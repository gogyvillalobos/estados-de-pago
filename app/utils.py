import hmac
import secrets
from functools import wraps

from flask import session, request, abort, flash, redirect, url_for
from flask_login import current_user
from markupsafe import Markup

from .models import db, Bitacora, MESES, ESTADOS_EP


# ---------- CSRF ----------
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def _check_csrf():
    from flask import current_app
    if not current_app.config.get("WTF_CSRF_ENABLED", True):
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
        if not token or not hmac.compare_digest(token, session.get("_csrf", "")):
            abort(400, "Token de seguridad inválido. Recarga la página e inténtalo de nuevo.")


# ---------- Permisos ----------
def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next=request.path))
        if not current_user.es_admin:
            flash("Esta acción requiere perfil administrador.", "danger")
            return redirect(url_for("reportes.dashboard"))
        return f(*args, **kwargs)
    return wrapper


def registrar(accion, detalle=""):
    uid = current_user.id if current_user and current_user.is_authenticated else None
    db.session.add(Bitacora(usuario_id=uid, accion=accion, detalle=detalle))


# ---------- Formatos (estilo chileno: 1.234.567,89) ----------
def fmt_num(value, decimales=0):
    if value is None or value == "":
        return ""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    s = f"{v:,.{decimales}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_money(value, decimales=0):
    if value is None or value == "":
        return ""
    s = fmt_num(value, decimales)
    return ("-$" + s[1:]) if s.startswith("-") else ("$" + s)


def fmt_pct(value, decimales=1):
    if value is None:
        return "—"
    return fmt_num(value, decimales) + "%"


def fmt_fecha(value, con_hora=True):
    if not value:
        return ""
    return value.strftime("%d-%m-%Y %H:%M" if con_hora else "%d-%m-%Y")


SEVERIDAD_BADGE = {"critica": "danger", "advertencia": "warning", "info": "info"}
SEVERIDAD_TXT = {"critica": "Crítica", "advertencia": "Advertencia", "info": "Info"}


def badge_severidad(sev):
    return Markup(f'<span class="badge text-bg-{SEVERIDAD_BADGE.get(sev, "secondary")}">'
                  f'{SEVERIDAD_TXT.get(sev, sev)}</span>')


ESTADO_BADGE = {"Recibido": "secondary", "En revisión": "primary", "Observado": "warning",
                "Aprobado": "success", "Pagado": "dark"}


def badge_estado(estado):
    return Markup(f'<span class="badge text-bg-{ESTADO_BADGE.get(estado, "secondary")}">{estado}</span>')


def init_app(app):
    app.before_request(_check_csrf)
    from .excel_parser import ETIQUETAS_TXT
    from .analisis import NOMBRES_ALERTA
    app.jinja_env.globals["nombres_alerta"] = NOMBRES_ALERTA
    app.jinja_env.globals.update(csrf_token=csrf_token, MESES=MESES, ESTADOS_EP=ESTADOS_EP, etiquetas=ETIQUETAS_TXT,
                                 badge_severidad=badge_severidad, badge_estado=badge_estado)
    app.jinja_env.filters.update(num=fmt_num, money=fmt_money, pct=fmt_pct, fecha=fmt_fecha)
