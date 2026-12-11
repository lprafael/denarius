from __future__ import annotations

import secrets
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Usuario, Webhook, WebhookDelivery
from app.schemas import (
    WebhookCreate,
    WebhookCreatedOut,
    WebhookDeliveryOut,
    WebhookOut,
    WebhookUpdate,
)
from app.security import ApiPrincipal, registrar_audit, require_scope
from app.webhooks import EVENTOS_WEBHOOK_VALIDOS, entregar_webhook_individual, validar_url_webhook_segura

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def _validar_url(url: str) -> None:
    try:
        validar_url_webhook_segura(url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _validar_evento(evento: str) -> None:
    if evento not in EVENTOS_WEBHOOK_VALIDOS:
        raise HTTPException(
            400,
            f"Evento inválido '{evento}'. Eventos permitidos: {', '.join(sorted(EVENTOS_WEBHOOK_VALIDOS))}",
        )


@router.get("", response_model=list[WebhookOut])
def listar_webhooks(
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    """Lista los webhooks configurados para la empresa."""
    return (
        db.query(Webhook)
        .filter(Webhook.empresa_id == principal.empresa_id)
        .order_by(Webhook.id.desc())
        .all()
    )


@router.post("", response_model=WebhookCreatedOut, status_code=201)
def crear_webhook(
    body: WebhookCreate,
    request: Request,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    """Registra un nuevo webhook. Si no se envía secreto, se genera uno aleatorio para HMAC-SHA256."""
    _validar_url(body.url)
    _validar_evento(body.evento)

    secreto = (body.secreto or "").strip() or f"whsec_{secrets.token_urlsafe(32)}"

    wh = Webhook(
        empresa_id=principal.empresa_id,
        url=body.url.strip(),
        evento=body.evento.strip(),
        descripcion=(body.descripcion or "").strip(),
        secreto=secreto,
        activo=True,
    )
    db.add(wh)
    db.commit()
    db.refresh(wh)

    ip = request.client.host if request.client else ""
    registrar_audit(
        db,
        accion="crear_webhook",
        empresa_id=principal.empresa_id,
        usuario_id=principal.id,
        entidad="webhook",
        entidad_id=str(wh.id),
        detalle=f"evento:{wh.evento} url:{wh.url}",
        ip=ip,
    )
    return wh


@router.put("/{webhook_id}", response_model=WebhookOut)
def actualizar_webhook(
    webhook_id: int,
    body: WebhookUpdate,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    wh = (
        db.query(Webhook)
        .filter(Webhook.id == webhook_id, Webhook.empresa_id == principal.empresa_id)
        .first()
    )
    if not wh:
        raise HTTPException(404, "Webhook no encontrado")

    if body.url is not None:
        _validar_url(body.url)
        wh.url = body.url.strip()
    if body.evento is not None:
        _validar_evento(body.evento)
        wh.evento = body.evento.strip()
    if body.descripcion is not None:
        wh.descripcion = body.descripcion.strip()
    if body.activo is not None:
        wh.activo = body.activo

    db.commit()
    db.refresh(wh)
    return wh


@router.delete("/{webhook_id}", status_code=204)
def eliminar_webhook(
    webhook_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    wh = (
        db.query(Webhook)
        .filter(Webhook.id == webhook_id, Webhook.empresa_id == principal.empresa_id)
        .first()
    )
    if not wh:
        raise HTTPException(404, "Webhook no encontrado")
    db.delete(wh)
    db.commit()


@router.post("/{webhook_id}/test", response_model=WebhookDeliveryOut)
def probar_webhook(
    webhook_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    """Envía un evento de prueba `webhook.test` firmado con HMAC-SHA256 al endpoint configurado."""
    wh = (
        db.query(Webhook)
        .filter(Webhook.id == webhook_id, Webhook.empresa_id == principal.empresa_id)
        .first()
    )
    if not wh:
        raise HTTPException(404, "Webhook no encontrado")

    delivery = entregar_webhook_individual(
        db,
        wh,
        "webhook.test",
        {"mensaje": "Evento de prueba desde Denarius Connect", "webhook_id": wh.id},
        max_retries=1,
    )
    return delivery


@router.get("/{webhook_id}/deliveries", response_model=list[WebhookDeliveryOut])
def listar_deliveries(
    webhook_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    """Consulta el historial de entregas de un webhook para diagnóstico."""
    wh = (
        db.query(Webhook)
        .filter(Webhook.id == webhook_id, Webhook.empresa_id == principal.empresa_id)
        .first()
    )
    if not wh:
        raise HTTPException(404, "Webhook no encontrado")

    return (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.webhook_id == wh.id)
        .order_by(WebhookDelivery.id.desc())
        .limit(min(limit, 200))
        .all()
    )
