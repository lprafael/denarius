from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import socket
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import Webhook, WebhookDelivery


EVENTOS_WEBHOOK_VALIDOS = {
    "*",
    "factura.creada",
    "factura.firmada",
    "factura.aprobada",
    "factura.rechazada",
    "factura.cancelada",
    "webhook.test",
}

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "169.254.169.254",
}


def _es_ip_prohibida(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validar_url_webhook_segura(url: str) -> None:
    """
    Protección anti-SSRF para URLs de webhooks:
    - Solo permite esquemas http/https (en producción exige https si está configurado).
    - Bloquea hostnames internos (localhost, .local, .internal, metadata cloud).
    - Bloquea IPs privadas, loopback, link-local y reservadas.
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("La URL del webhook debe comenzar con http:// o https://")
    if settings.sifen_ambiente == "prod" and settings.webhook_require_https_in_prod and parsed.scheme != "https":
        raise ValueError("En ambiente de producción los webhooks deben usar HTTPS obligatoriamente")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("La URL del webhook debe contener un hostname válido")

    if settings.webhook_allow_private_ips:
        return

    if host in _BLOCKED_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"Host bloqueado por política anti-SSRF: '{host}'")

    # Si es literal IP, validarlo directamente
    try:
        if _es_ip_prohibida(host):
            raise ValueError(f"IP privada o reservada bloqueada por política anti-SSRF: '{host}'")
        return
    except ValueError as exc:
        if "bloqueada por política anti-SSRF" in str(exc):
            raise

    # Si es dominio, verificar IPs resueltas si DNS está disponible
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        for info in infos:
            resolved_ip = info[4][0]
            if _es_ip_prohibida(resolved_ip):
                raise ValueError(f"El dominio '{host}' resuelve a una IP privada/reservada bloqueada por política anti-SSRF")
    except socket.gaierror:
        # Si el DNS no resuelve en entorno sin salida a internet (ej. tests/offline), no bloquear el alta
        pass


def firmar_payload_webhook(payload_bytes: bytes, secreto: str, timestamp: str) -> str:
    """
    Calcula la firma HMAC-SHA256 sobre `<timestamp>.<payload>` para evitar replay attacks.
    Formato del header X-Denarius-Signature: `sha256=<hex>`.
    """
    mensaje = f"{timestamp}.".encode("utf-8") + payload_bytes
    firma = hmac.new(secreto.encode("utf-8"), mensaje, hashlib.sha256).hexdigest()
    return f"sha256={firma}"


def construir_envelope(evento: str, empresa_id: int, data: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    return {
        "id": delivery_id,
        "evento": evento,
        "empresa_id": empresa_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }


def entregar_webhook_individual(
    db: Session,
    webhook: Webhook,
    evento: str,
    data: dict[str, Any],
    *,
    max_retries: int | None = None,
    timeout: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> WebhookDelivery:
    """Ejecuta el envío HTTP de un webhook con firma HMAC-SHA256 y registra el resultado."""
    delivery_id = str(uuid.uuid4())
    envelope = construir_envelope(evento, webhook.empresa_id, data, delivery_id)
    payload_str = json.dumps(envelope, ensure_ascii=False, default=str)
    payload_bytes = payload_str.encode("utf-8")
    ts = str(int(time.time()))

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Denarius-Connect/1.0",
        "X-Denarius-Event": evento,
        "X-Denarius-Delivery": delivery_id,
        "X-Denarius-Timestamp": ts,
    }
    if webhook.secreto:
        headers["X-Denarius-Signature"] = firmar_payload_webhook(payload_bytes, webhook.secreto, ts)

    reintentos = max(1, max_retries if max_retries is not None else settings.webhook_max_retries)
    timeout_s = timeout if timeout is not None else settings.webhook_timeout_seconds

    status_code: int | None = None
    response_body = ""
    success = False
    error_msg = ""
    intentos_hechos = 0

    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        for intento in range(1, reintentos + 1):
            intentos_hechos = intento
            try:
                resp = client.post(webhook.url, content=payload_bytes, headers=headers)
                status_code = resp.status_code
                response_body = (resp.text or "")[:2000]
                if 200 <= resp.status_code < 300:
                    success = True
                    error_msg = ""
                    break
                error_msg = f"HTTP {resp.status_code}"
                # No reintentar errores 4xx salvo 429
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    break
            except Exception as exc:
                error_msg = str(exc)[:1000]

            if intento < reintentos:
                time.sleep(min(2 ** (intento - 1), 4))

    delivery = WebhookDelivery(
        webhook_id=webhook.id,
        empresa_id=webhook.empresa_id,
        delivery_id=delivery_id,
        evento=evento,
        payload_json=payload_str,
        status_code=status_code,
        response_body=response_body,
        success=success,
        intentos=intentos_hechos,
        error=error_msg,
    )
    db.add(delivery)
    db.commit()
    db.refresh(delivery)
    return delivery


def _dispatch_worker(empresa_id: int, evento: str, data: dict[str, Any]) -> None:
    """Worker ejecutado en segundo plano con sesión propia de base de datos."""
    db = SessionLocal()
    try:
        webhooks = (
            db.query(Webhook)
            .filter(
                Webhook.empresa_id == empresa_id,
                Webhook.activo == True,
                Webhook.evento.in_([evento, "*"]),
            )
            .all()
        )
        for wh in webhooks:
            try:
                entregar_webhook_individual(db, wh, evento, data)
            except Exception:
                db.rollback()
    finally:
        db.close()


def disparar_evento_webhook(
    empresa_id: int,
    evento: str,
    data: dict[str, Any],
    background_tasks: BackgroundTasks | None = None,
) -> None:
    """Encola el envío de webhooks suscritos al evento para la empresa."""
    if background_tasks is not None:
        background_tasks.add_task(_dispatch_worker, empresa_id, evento, data)
    else:
        _dispatch_worker(empresa_id, evento, data)
