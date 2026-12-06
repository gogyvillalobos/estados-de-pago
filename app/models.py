import json
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
         "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]

ESTADOS_EP = ["Recibido", "En revisión", "Observado", "Aprobado", "Pagado"]

# Flujo de aprobación: estado -> (estados siguientes, ¿solo administrador?)
FLUJO = {
    "Recibido": [("En revisión", False)],
    "En revisión": [("Observado", False), ("Aprobado", True)],
    "Observado": [("En revisión", False)],
    "Aprobado": [("Pagado", True)],
    "Pagado": [],
}
# Días máximos recomendados en cada estado antes de avisar (editable en Configuración)
PLAZOS_FLUJO = {"Recibido": 3, "En revisión": 7, "Observado": 10, "Aprobado": 30}


def ahora():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Usuario(UserMixin, db.Model):
    __tablename__ = "usuarios"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    nombre = db.Column(db.String(255), nullable=False)
    cargo = db.Column(db.String(255))
    telefono = db.Column(db.String(50))
    rol = db.Column(db.String(20), nullable=False, default="usuario")  # admin | usuario | mandante
    contratos_json = db.Column(db.Text)  # perfil mandante: ids de contratos que puede ver
    activo = db.Column(db.Boolean, nullable=False, default=True)
    debe_cambiar_password = db.Column(db.Boolean, nullable=False, default=False)
    password_hash = db.Column(db.String(255), nullable=False)
    creado = db.Column(db.DateTime, default=ahora)
    ultimo_acceso = db.Column(db.DateTime)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def es_admin(self):
        return self.rol == "admin"

    @property
    def es_mandante(self):
        return self.rol == "mandante"

    @property
    def contratos_ids(self):
        try:
            return [int(i) for i in json.loads(self.contratos_json or "[]")]
        except (ValueError, TypeError):
            return []

    @property
    def is_active(self):
        return self.activo


class Contrato(db.Model):
    __tablename__ = "contratos"
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(100), unique=True, nullable=False)
    nombre = db.Column(db.String(255), nullable=False)
    mandante = db.Column(db.String(255))
    contratista = db.Column(db.String(255))
    moneda = db.Column(db.String(10), default="CLP")
    monto_contrato = db.Column(db.Float)
    fecha_inicio = db.Column(db.Date)
    fecha_termino = db.Column(db.Date)
    activo = db.Column(db.Boolean, default=True)
    notas = db.Column(db.Text)
    boleta_numero = db.Column(db.String(100))
    boleta_monto = db.Column(db.Float)
    boleta_vencimiento = db.Column(db.Date)
    boleta_origen = db.Column(db.String(200))
    componentes_json = db.Column(db.Text)  # nombres de componentes definidos por el administrador
    programa_json = db.Column(db.Text)  # programa de pagos: {"AAAA-MM": monto del mes}

    @property
    def programa(self):
        try:
            return {k: float(v) for k, v in json.loads(self.programa_json or "{}").items()}
        except (ValueError, TypeError):
            return {}  # "manual" o el documento del que se leyó
    # Último mapeo de columnas confirmado (campo -> texto de encabezado), para reutilizarlo
    mapeo_json = db.Column(db.Text)
    creado = db.Column(db.DateTime, default=ahora)

    estados = db.relationship("EstadoPago", backref="contrato", lazy="dynamic",
                              cascade="all, delete-orphan")

    @property
    def dias_boleta(self):
        if not self.boleta_vencimiento:
            return None
        from datetime import date
        return (self.boleta_vencimiento - date.today()).days

    @property
    def mapeo(self):
        return json.loads(self.mapeo_json) if self.mapeo_json else {}

    @mapeo.setter
    def mapeo(self, value):
        self.mapeo_json = json.dumps(value or {}, ensure_ascii=False)

    def estados_ordenados(self):
        return self.estados.order_by(EstadoPago.anio, EstadoPago.mes).all()


class EstadoPago(db.Model):
    __tablename__ = "estados_pago"
    __table_args__ = (db.UniqueConstraint("contrato_id", "anio", "mes", name="uq_ep_contrato_periodo"),)
    id = db.Column(db.Integer, primary_key=True)
    contrato_id = db.Column(db.Integer, db.ForeignKey("contratos.id"), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False, index=True)
    mes = db.Column(db.Integer, nullable=False)
    numero = db.Column(db.Integer)
    estado = db.Column(db.String(30), default="Recibido")
    observaciones = db.Column(db.Text)
    responsable_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    responsable = db.relationship("Usuario", foreign_keys=[responsable_id])
    fecha_estado = db.Column(db.DateTime)  # desde cuándo está en el estado actual

    # Totales calculados desde las partidas
    monto_contrato = db.Column(db.Float, default=0)
    monto_anterior = db.Column(db.Float, default=0)
    monto_periodo = db.Column(db.Float, default=0)
    monto_acumulado = db.Column(db.Float, default=0)
    # Total informado en la fila "TOTAL" del Excel (si existe)
    total_excel_periodo = db.Column(db.Float)
    total_excel_acumulado = db.Column(db.Float)

    archivo_nombre = db.Column(db.String(255))
    archivo_datos = db.Column(db.LargeBinary)
    archivo_fecha = db.Column(db.DateTime)  # fecha de modificación del Excel (dentro del zip)
    archivo_sha = db.Column(db.String(64))
    archivo_ruta = db.Column(db.Text)  # ruta dentro del zip
    hoja = db.Column(db.String(255))
    mapeo_json = db.Column(db.Text)
    # Valores leídos de la carátula (valor contrato, cobrado a la fecha, reajustes, IVA, etc.)
    resumen_json = db.Column(db.Text)
    # Datos generales detectados (N° contrato, fechas, etc.)
    meta_json = db.Column(db.Text)

    subido_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    subido_por = db.relationship("Usuario", foreign_keys=[subido_por_id])
    creado = db.Column(db.DateTime, default=ahora)
    actualizado = db.Column(db.DateTime, default=ahora, onupdate=ahora)

    partidas = db.relationship("Partida", backref="estado_pago", lazy="dynamic",
                               cascade="all, delete-orphan", order_by="Partida.orden")
    alertas = db.relationship("Alerta", backref="estado_pago", lazy="dynamic",
                              cascade="all, delete-orphan")
    documentos = db.relationship("Documento", backref="estado_pago", lazy="dynamic",
                                 cascade="all, delete-orphan")

    @property
    def periodo(self):
        return f"{MESES[self.mes - 1]} {self.anio}"

    @property
    def clave_periodo(self):
        return self.anio * 12 + (self.mes - 1)

    @property
    def avance(self):
        base = self.monto_contrato or (self.contrato.monto_contrato if self.contrato else 0)
        return (self.monto_acumulado / base * 100) if base else None

    historial = db.relationship("HistorialEstado", backref="estado_pago", lazy="dynamic",
                                cascade="all, delete-orphan", order_by="HistorialEstado.fecha.desc()")
    correcciones = db.relationship("Correccion", backref="estado_pago", lazy="dynamic",
                                   cascade="all, delete-orphan", order_by="Correccion.id")

    @property
    def dias_en_estado(self):
        desde = self.fecha_estado or self.creado
        return (ahora() - desde).days if desde else 0

    @property
    def resumen(self):
        return json.loads(self.resumen_json) if self.resumen_json else {}

    @property
    def meta(self):
        return json.loads(self.meta_json) if self.meta_json else {}

    def alertas_abiertas(self):
        return self.alertas.filter_by(resuelta=False)

    def anterior(self):
        return (EstadoPago.query.filter(EstadoPago.contrato_id == self.contrato_id)
                .filter((EstadoPago.anio * 12 + EstadoPago.mes) < (self.anio * 12 + self.mes))
                .order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).first())

    def siguiente(self):
        return (EstadoPago.query.filter(EstadoPago.contrato_id == self.contrato_id)
                .filter((EstadoPago.anio * 12 + EstadoPago.mes) > (self.anio * 12 + self.mes))
                .order_by(EstadoPago.anio, EstadoPago.mes).first())


class Partida(db.Model):
    __tablename__ = "partidas"
    id = db.Column(db.Integer, primary_key=True)
    estado_pago_id = db.Column(db.Integer, db.ForeignKey("estados_pago.id"), nullable=False, index=True)
    orden = db.Column(db.Integer)
    fila_excel = db.Column(db.Integer)
    # partida | titulo | agrupador (subtotal de capítulo) | resumen (reajuste, IVA, etc.)
    tipo_fila = db.Column(db.String(20), default="partida")
    item = db.Column(db.Text)
    descripcion = db.Column(db.Text)
    unidad = db.Column(db.Text)
    cant_contrato = db.Column(db.Float)
    precio_unitario = db.Column(db.Float)
    monto_contrato = db.Column(db.Float)
    cant_anterior = db.Column(db.Float)
    cant_periodo = db.Column(db.Float)
    cant_acumulada = db.Column(db.Float)
    monto_anterior = db.Column(db.Float)
    monto_periodo = db.Column(db.Float)
    monto_acumulado = db.Column(db.Float)
    porcentaje_avance = db.Column(db.Float)

    @property
    def es_partida(self):
        return self.tipo_fila == "partida"

    @property
    def clave(self):
        """Clave para relacionar la misma partida entre meses."""
        import re
        if self.item and self.tipo_fila == "partida":
            return "i:" + str(self.item).strip().lower()
        desc = re.sub(r"\(.*?\)|[0-9.,%]+", " ", str(self.descripcion or "").lower())
        return self.tipo_fila[:1] + ":" + " ".join(desc.split())


class Alerta(db.Model):
    __tablename__ = "alertas"
    id = db.Column(db.Integer, primary_key=True)
    estado_pago_id = db.Column(db.Integer, db.ForeignKey("estados_pago.id"), nullable=False, index=True)
    severidad = db.Column(db.String(20), nullable=False)  # critica | advertencia | info
    tipo = db.Column(db.String(60), nullable=False)
    mensaje = db.Column(db.Text, nullable=False)
    item = db.Column(db.Text)
    valor_esperado = db.Column(db.Float)
    valor_encontrado = db.Column(db.Float)
    resuelta = db.Column(db.Boolean, default=False)
    resuelta_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    resuelta_por = db.relationship("Usuario")
    comentario = db.Column(db.Text)
    creado = db.Column(db.DateTime, default=ahora)

    @property
    def diferencia(self):
        if self.valor_esperado is None or self.valor_encontrado is None:
            return None
        return self.valor_encontrado - self.valor_esperado


class CargaTemporal(db.Model):
    """Archivo subido que aún no se confirma (paso de revisión del mapeo)."""
    __tablename__ = "cargas_temporales"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False)
    contrato_id = db.Column(db.Integer, db.ForeignKey("contratos.id"), nullable=False)
    contrato = db.relationship("Contrato")
    anio = db.Column(db.Integer, nullable=False)
    mes = db.Column(db.Integer, nullable=False)
    archivo_nombre = db.Column(db.String(255))
    archivo_datos = db.Column(db.LargeBinary, nullable=False)
    reemplazar = db.Column(db.Boolean, default=False)
    creado = db.Column(db.DateTime, default=ahora)


class Bitacora(db.Model):
    __tablename__ = "bitacora"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    usuario = db.relationship("Usuario")
    accion = db.Column(db.String(100), nullable=False)
    detalle = db.Column(db.Text)
    fecha = db.Column(db.DateTime, default=ahora, index=True)


class Configuracion(db.Model):
    __tablename__ = "configuracion"
    clave = db.Column(db.String(100), primary_key=True)
    valor = db.Column(db.Text)


# Categorías de documentos según las carpetas del zip mensual (a) Carátula, b) Detalle imputaciones, ...)
CATEGORIAS_DOC = [
    ("caratula", "Carátula", True, ("caratula",)),
    ("imputaciones", "Detalle imputaciones", True, ("imputacion", "imputaciones", "ceco")),
    ("avance_fisico", "Respaldo avance físico", True, ("avance fisico", "respaldo")),
    ("f30_1", "F30-1", True, ("f30 1", "f301")),
    ("f30", "F30", True, ("f30",)),
    ("boleta", "Boleta de garantía", False, ("boleta", "garantia")),
    ("kpi", "KPI", False, ("kpi",)),
    ("inicial", "EDP inicial / detalle", False, ("inicial", "detalle")),
    ("otros", "Otros", False, ()),
]


class Documento(db.Model):
    __tablename__ = "documentos"
    id = db.Column(db.Integer, primary_key=True)
    estado_pago_id = db.Column(db.Integer, db.ForeignKey("estados_pago.id"), nullable=False, index=True)
    categoria = db.Column(db.String(30), default="otros")
    carpeta = db.Column(db.Text)
    nombre = db.Column(db.Text, nullable=False)
    ruta = db.Column(db.Text)
    tamano = db.Column(db.Integer)
    sha256 = db.Column(db.String(64), index=True)
    fecha_archivo = db.Column(db.DateTime)
    datos = db.Column(db.LargeBinary)
    texto = db.Column(db.Text)  # texto extraído (PDF digitales); "" si es escaneado
    subido_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)


class HistorialEstado(db.Model):
    __tablename__ = "historial_estados"
    id = db.Column(db.Integer, primary_key=True)
    estado_pago_id = db.Column(db.Integer, db.ForeignKey("estados_pago.id"), nullable=False, index=True)
    desde = db.Column(db.String(30))
    hasta = db.Column(db.String(30), nullable=False)
    comentario = db.Column(db.Text)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    usuario = db.relationship("Usuario")
    fecha = db.Column(db.DateTime, default=ahora)


def config_get(clave, defecto=None):
    c = db.session.get(Configuracion, clave)
    if not c or c.valor is None:
        return defecto
    try:
        return json.loads(c.valor)
    except ValueError:
        return c.valor


def config_set(clave, valor):
    c = db.session.get(Configuracion, clave)
    texto = json.dumps(valor, ensure_ascii=False)
    if c:
        c.valor = texto
    else:
        db.session.add(Configuracion(clave=clave, valor=texto))


class Correccion(db.Model):
    """Corrección manual de una cifra o texto de un EP (partida o carátula), con su valor original."""
    __tablename__ = "correcciones"
    id = db.Column(db.Integer, primary_key=True)
    estado_pago_id = db.Column(db.Integer, db.ForeignKey("estados_pago.id"), nullable=False, index=True)
    partida_id = db.Column(db.Integer)  # None = valor de carátula
    fila_excel = db.Column(db.Integer)
    item = db.Column(db.Text)
    campo = db.Column(db.String(60), nullable=False)
    valor_anterior = db.Column(db.Text)
    valor_nuevo = db.Column(db.Text)
    motivo = db.Column(db.Text)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    usuario = db.relationship("Usuario")
    fecha = db.Column(db.DateTime, default=ahora)
