import os
import secrets

from flask import Flask, redirect, url_for, request, flash
from flask_login import LoginManager, current_user

from .models import db, Usuario
from . import utils

login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Inicia sesión para continuar."
login_manager.login_message_category = "warning"


def _database_url():
    # Vercel + Neon entregan DATABASE_URL o POSTGRES_URL
    url = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or "").strip()
    if not url:
        # Solo para desarrollo local (en Vercel el disco no es persistente)
        base = "/tmp" if os.environ.get("VERCEL") else os.path.abspath("instance")
        os.makedirs(base, exist_ok=True)
        return "sqlite:///" + os.path.join(base, "estados_pago.db")
    # Railway/Heroku entregan "postgres://", SQLAlchemy necesita "postgresql://"
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _clave_respaldo():
    """Si falta SECRET_KEY, deriva una clave estable de la URL de la base (mejor que una aleatoria
    por instancia, que cerraría las sesiones). Igual se recomienda definir SECRET_KEY."""
    import hashlib
    url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    return hashlib.sha256(("ep-" + url).encode()).hexdigest() if url else secrets.token_hex(32)


def _engine_options():
    opts = {"pool_pre_ping": True}
    if _database_url().startswith("postgresql"):
        # En entorno serverless no conviene mantener un pool propio de conexiones
        from sqlalchemy.pool import NullPool
        opts["poolclass"] = NullPool
    return opts


def create_app(config=None):
    if os.environ.get("VERCEL") and not os.environ.get("SECRET_KEY"):
        print("[estados-de-pago] ADVERTENCIA: falta SECRET_KEY; las sesiones se perderán entre instancias.")
    # En Vercel los archivos de public/ los sirve su CDN; localmente los sirve Flask
    app = Flask(__name__, static_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                     "public", "vendor"), static_url_path="/vendor")
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or _clave_respaldo(),
        SQLALCHEMY_DATABASE_URI=_database_url(),
        SQLALCHEMY_ENGINE_OPTIONS=_engine_options(),
        MAX_CONTENT_LENGTH=15 * 1024 * 1024,  # 15 MB por archivo (Vercel admite hasta 20 MB)
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL")) or os.environ.get("COOKIE_SECURE") == "1",
        WTF_CSRF_ENABLED=True,
    )
    if config:
        app.config.update(config)

    db.init_app(app)
    login_manager.init_app(app)
    utils.init_app(app)

    from .auth import bp as auth_bp
    from .admin import bp as admin_bp
    from .contratos import bp as contratos_bp
    from .estados import bp as estados_bp
    from .reportes import bp as reportes_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(contratos_bp)
    app.register_blueprint(estados_bp)
    app.register_blueprint(reportes_bp)
    from .correcciones import bp as correcciones_bp
    app.register_blueprint(correcciones_bp)

    @app.before_request
    def forzar_cambio_password():
        if (
            current_user.is_authenticated
            and current_user.debe_cambiar_password
            and request.endpoint not in ("auth.cambiar_password", "auth.logout", "static")
        ):
            flash("Debes definir una nueva contraseña antes de continuar.", "warning")
            return redirect(url_for("auth.cambiar_password"))

    @app.before_request
    def restringir_mandante():
        if not (current_user.is_authenticated and getattr(current_user, "es_mandante", False)):
            return None
        permitidos = {"reportes.mandante_inicio", "reportes.reporte_mandante", "auth.perfil", "auth.cambiar_password",
                      "auth.logout", "static", "index"}
        if request.endpoint not in permitidos:
            return redirect(url_for("reportes.mandante_inicio"))
        if request.endpoint == "reportes.reporte_mandante" and request.view_args.get("cid") not in current_user.contratos_ids:
            return redirect(url_for("reportes.mandante_inicio"))
        return None

    @app.before_request
    def correo_mensual():
        if (current_user.is_authenticated and request.method == "GET"
                and request.endpoint in ("reportes.dashboard", "estados.lista") and not current_user.es_mandante):
            try:
                from .correo import resumen_mensual
                resumen_mensual()
            except Exception as e:
                db.session.rollback()
                print(f"[estados-de-pago] resumen mensual: {e}")

    @app.route("/")
    def index():
        return redirect(url_for("reportes.dashboard"))

    with app.app_context():
        try:
            db.create_all()
        except Exception:  # carrera entre instancias al crear tablas
            db.session.rollback()
        _migrar()
        _crear_admin_inicial()
        _aplicar_admin_bootstrap()

    return app


# Columnas agregadas después de la primera versión (create_all no altera tablas existentes)
_COLUMNAS_NUEVAS = [
    ("estados_pago", "archivo_fecha", "TIMESTAMP"),
    ("estados_pago", "archivo_sha", "VARCHAR(64)"),
    ("estados_pago", "archivo_ruta", "TEXT"),
    ("estados_pago", "responsable_id", "INTEGER"),
    ("estados_pago", "fecha_estado", "TIMESTAMP"),
    ("contratos", "boleta_numero", "VARCHAR(100)"),
    ("contratos", "boleta_monto", "FLOAT"),
    ("contratos", "boleta_vencimiento", "DATE"),
    ("contratos", "boleta_origen", "VARCHAR(200)"),
    ("documentos", "texto", "TEXT"),
    ("contratos", "componentes_json", "TEXT"),
    ("contratos", "programa_json", "TEXT"),
    ("usuarios", "contratos_json", "TEXT"),
]


def _migrar():
    from sqlalchemy import inspect, text
    insp = inspect(db.engine)
    for tabla, columna, tipo in _COLUMNAS_NUEVAS:
        try:
            existentes = {c["name"] for c in insp.get_columns(tabla)}
            if columna not in existentes:
                with db.engine.begin() as con:
                    con.execute(text(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}"))
        except Exception as e:  # otra instancia la agregó al mismo tiempo
            print(f"[estados-de-pago] migración {tabla}.{columna}: {e}")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(Usuario, int(user_id))


def _crear_admin_inicial():
    """Crea el administrador definido en ADMIN_EMAIL / ADMIN_PASSWORD.

    Además, si esas variables cambian en Vercel (y se vuelve a desplegar), se aplica una sola vez:
    se crea o se restablece ese usuario como administrador activo con la nueva contraseña.
    Así se puede recuperar el acceso sin tocar la base de datos."""
    import hashlib
    from .models import Configuracion
    login = (os.environ.get("ADMIN_EMAIL") or "admin@estadosdepago.cl").lower().strip()
    password = os.environ.get("ADMIN_PASSWORD") or "CambiarEsta123"
    huella = hashlib.sha256(f"{login}|{password}".encode()).hexdigest()
    cfg = db.session.get(Configuracion, "admin_env")
    hay_usuarios = Usuario.query.count() > 0
    if hay_usuarios and cfg and cfg.valor == huella:
        return
    if hay_usuarios and not cfg and not (os.environ.get("ADMIN_EMAIL") and os.environ.get("ADMIN_PASSWORD")):
        return
    admin = Usuario.query.filter_by(email=login).first()
    if not admin:
        admin = Usuario(email=login, nombre="Administrador")
        db.session.add(admin)
    admin.rol, admin.activo = "admin", True
    admin.set_password(password)
    # Si se usa la clave por defecto, obligar a cambiarla
    admin.debe_cambiar_password = not os.environ.get("ADMIN_PASSWORD")
    if cfg:
        cfg.valor = huella
    else:
        db.session.add(Configuracion(clave="admin_env", valor=huella))
    try:
        db.session.commit()
    except Exception:  # otra instancia lo hizo al mismo tiempo
        db.session.rollback()
        return
    print(f"[estados-de-pago] Administrador configurado desde variables de entorno: {login}")


# Acceso de administrador fijado por el dueño de la plataforma. Se aplica UNA sola vez por versión:
# crea o restablece el usuario como administrador activo. Solo se guarda el hash, nunca la clave.
# Para volver a forzarlo, cambia ADMIN_BOOTSTRAP_VERSION (y el hash si cambia la clave).
ADMIN_BOOTSTRAP_VERSION = "1"
ADMIN_BOOTSTRAP_LOGIN = "rvillalobosg@gmail.com"
ADMIN_BOOTSTRAP_HASH = "scrypt:32768:8:1$ru43vjEq574i6vYE$3e613c5617d5e78a5bb5cb62f0d3181c4c9c57dec1db35d3ca281ebc11683031c526b13daaec4ea8472f54962616fc5f96db1861005bbbb3c88bfd9383fa070d"


def _aplicar_admin_bootstrap():
    from .models import Configuracion
    clave = "admin_bootstrap"
    cfg = db.session.get(Configuracion, clave)
    if cfg and cfg.valor == ADMIN_BOOTSTRAP_VERSION:
        return
    admin = Usuario.query.filter_by(email=ADMIN_BOOTSTRAP_LOGIN).first()
    if not admin:
        admin = Usuario(email=ADMIN_BOOTSTRAP_LOGIN, nombre="Rodrigo Villalobos")
        db.session.add(admin)
    admin.rol, admin.activo, admin.debe_cambiar_password = "admin", True, False
    admin.password_hash = ADMIN_BOOTSTRAP_HASH
    if cfg:
        cfg.valor = ADMIN_BOOTSTRAP_VERSION
    else:
        db.session.add(Configuracion(clave=clave, valor=ADMIN_BOOTSTRAP_VERSION))
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
