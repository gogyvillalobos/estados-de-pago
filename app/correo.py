"""Envío de correos de resumen mediante la API de Resend (https://resend.com)."""
import json
import urllib.error
import urllib.request
from datetime import date

from flask import render_template, url_for

from .models import db, EstadoPago, Alerta, Contrato, MESES, config_get, config_set

DEFECTO = {"activo": False, "api_key": "", "remitente": "Gestión de Contrato <onboarding@resend.dev>",
           "destinatarios": "", "al_cargar": True, "mensual": True, "dia_mensual": 1}


def config():
    cfg = {**DEFECTO, **(config_get("correo") or {})}
    if cfg.get("remitente") == "Estados de Pago <onboarding@resend.dev>":  # nombre anterior del sitio
        cfg["remitente"] = DEFECTO["remitente"]
    return cfg


def destinatarios(cfg=None):
    cfg = cfg or config()
    return [d.strip() for d in (cfg.get("destinatarios") or "").replace(";", ",").split(",") if "@" in d]


def enviar(asunto, html, cfg=None):
    """Devuelve (ok, mensaje)."""
    cfg = cfg or config()
    para = destinatarios(cfg)
    if not cfg.get("api_key") or not para:
        return False, "Falta la clave de Resend o los destinatarios."
    cuerpo = json.dumps({"from": cfg.get("remitente") or DEFECTO["remitente"], "to": para,
                         "subject": asunto, "html": html}).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=cuerpo, method="POST", headers={
        "Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json",
        "User-Agent": "estados-de-pago/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return True, f"Enviado a {', '.join(para)}."
    except urllib.error.HTTPError as e:
        detalle = e.read().decode(errors="ignore")[:300]
        return False, f"Resend respondió {e.code}: {detalle}"
    except Exception as e:
        return False, f"No se pudo conectar con Resend: {e}"


def _base_url():
    try:
        return url_for("reportes.dashboard", _external=True).rsplit("/panel", 1)[0]
    except Exception:
        return ""


def notificar_carga(ep_ids):
    """Un solo correo con los EP recién cargados que tienen alertas críticas abiertas."""
    cfg = config()
    if not (cfg["activo"] and cfg["al_cargar"]) or not ep_ids:
        return None
    eps = [e for e in EstadoPago.query.filter(EstadoPago.id.in_(ep_ids)).all()
           if e.alertas.filter_by(resuelta=False, severidad="critica").count()]
    if not eps:
        return None
    eps.sort(key=lambda e: (e.anio, e.mes))
    filas = [(e, e.alertas.filter_by(resuelta=False, severidad="critica").all()) for e in eps]
    html = render_template("correo/carga.html", filas=filas, base=_base_url())
    n = sum(len(a) for _, a in filas)
    return enviar(f"Estados de pago: {n} alerta(s) crítica(s) en {len(eps)} EP cargado(s)", html, cfg)


def resumen_mensual(forzar=False):
    """Resumen del último mes con EP. Se envía una vez por mes, desde el día configurado."""
    cfg = config()
    hoy = date.today()
    clave = f"{hoy.year}-{hoy.month:02d}"
    if not forzar:
        if not (cfg["activo"] and cfg["mensual"]) or hoy.day < int(cfg.get("dia_mensual") or 1):
            return None
        if config_get("correo_mensual_enviado") == clave:
            return None
        config_set("correo_mensual_enviado", clave)  # se marca antes para no repetir si falla
        db.session.commit()
    ult = EstadoPago.query.order_by(EstadoPago.anio.desc(), EstadoPago.mes.desc()).first()
    if not ult:
        return False, "No hay estados de pago cargados."
    from .reportes import flujo_aprobacion
    eps = EstadoPago.query.filter_by(anio=ult.anio, mes=ult.mes).all()
    abiertas = dict(db.session.query(Alerta.severidad, db.func.count()).filter(Alerta.resuelta.is_(False))
                    .group_by(Alerta.severidad).all())
    _, detenidos = flujo_aprobacion()
    boletas = [c for c in Contrato.query.filter(Contrato.activo.is_(True), Contrato.boleta_vencimiento.isnot(None)).all()
               if c.dias_boleta <= 60]
    html = render_template("correo/mensual.html", eps=eps, periodo=f"{MESES[ult.mes - 1]} {ult.anio}",
                           anio=ult.anio, mes=ult.mes, abiertas=abiertas, detenidos=detenidos,
                           boletas=boletas, base=_base_url())
    return enviar(f"Resumen mensual de estados de pago · {MESES[ult.mes - 1]} {ult.anio}", html, cfg)
