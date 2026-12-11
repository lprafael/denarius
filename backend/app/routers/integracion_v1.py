from __future__ import annotations

from pathlib import Path
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Certificado, Cliente, Empresa, Emisor, Producto, Usuario
from app.routers import clientes as clientes_router
from app.routers import facturas as facturas_router
from app.routers import productos as productos_router
from app.routers import webhooks as webhooks_router
from app.schemas import (
    ClienteCreate,
    ClienteOut,
    FacturaCreate,
    FacturaDetalle,
    FacturaOut,
    IntegracionStatusOut,
    ProductoCreate,
    ProductoOut,
    ProductoUpdate,
    WebhookCreate,
    WebhookCreatedOut,
    WebhookDeliveryOut,
    WebhookOut,
    WebhookUpdate,
)
from app.security import ApiPrincipal, get_current_user, require_scope

router = APIRouter(prefix="/api/v1", tags=["integracion-v1"])


@router.get("/status", response_model=IntegracionStatusOut)
def estado_integracion(
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(get_current_user),
):
    """
    Verifica la conectividad, credenciales (API Key o JWT), estado del emisor
    y vigencia del certificado digital de la empresa.
    """
    empresa = db.query(Empresa).filter(Empresa.id == principal.empresa_id).first()
    if not empresa:
        raise HTTPException(404, "Empresa no encontrada")

    emisor = db.query(Emisor).filter(Emisor.empresa_id == principal.empresa_id).first()
    cert = (
        db.query(Certificado)
        .filter(Certificado.empresa_id == principal.empresa_id, Certificado.activo == True)
        .order_by(Certificado.id.desc())
        .first()
    )

    if isinstance(principal, ApiPrincipal):
        auth_mode = "api_key"
        scopes = sorted(principal.scopes)
    else:
        auth_mode = "jwt"
        scopes = ["*"]

    return IntegracionStatusOut(
        ok=True,
        api_version="v1",
        sifen_ambiente=settings.sifen_ambiente,
        auth_mode=auth_mode,
        empresa_id=empresa.id,
        empresa_nombre=empresa.nombre,
        emisor_ruc=emisor.ruc_con_dv if emisor else "",
        emisor_razon_social=emisor.razon_social if emisor else "",
        ultimo_num_doc=emisor.ultimo_num_doc if emisor else 0,
        certificado_activo=cert is not None,
        certificado_vence=cert.fecha_venc if cert else None,
        scopes=scopes,
    )


# ---------------------------------------------------------------------------
# Facturas v1
# ---------------------------------------------------------------------------
@router.post("/facturas", response_model=FacturaOut, status_code=201)
def v1_crear_factura(
    body: FacturaCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:write")),
):
    return facturas_router.crear(
        body=body,
        request=request,
        background_tasks=background_tasks,
        idempotency_key=idempotency_key,
        db=db,
        usuario=principal,
    )


@router.get("/facturas", response_model=list[FacturaOut])
def v1_listar_facturas(
    skip: int = 0,
    limit: int = 100,
    estado: str | None = None,
    external_id: str | None = None,
    cdc: str | None = None,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.listar(
        skip=skip,
        limit=limit,
        estado=estado,
        external_id=external_id,
        cdc=cdc,
        db=db,
        usuario=principal,
    )


@router.get("/facturas/by-cdc/{cdc}", response_model=FacturaDetalle)
def v1_obtener_por_cdc(
    cdc: str,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.obtener_por_cdc(cdc=cdc, db=db, usuario=principal)


@router.get("/facturas/by-external-id/{external_id}", response_model=FacturaDetalle)
def v1_obtener_por_external_id(
    external_id: str,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.obtener_por_external_id(external_id=external_id, db=db, usuario=principal)


@router.get("/facturas/{factura_id}", response_model=FacturaDetalle)
def v1_obtener_factura(
    factura_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.obtener(factura_id=factura_id, db=db, usuario=principal)


@router.get("/facturas/{factura_id}/xml", response_class=PlainTextResponse)
def v1_exportar_xml(
    factura_id: int,
    firmado: bool = False,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.exportar_xml(factura_id=factura_id, firmado=firmado, db=db, usuario=principal)


@router.get("/facturas/{factura_id}/kude", response_class=HTMLResponse)
def v1_generar_kude(
    factura_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.generar_kude(factura_id=factura_id, db=db, usuario=principal)


@router.post("/facturas/{factura_id}/firmar", response_model=FacturaOut)
def v1_firmar_factura(
    factura_id: int,
    cert_password: str = "",
    request: Request = None,
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:write")),
):
    return facturas_router.firmar(
        factura_id=factura_id,
        cert_password=cert_password,
        request=request,
        background_tasks=background_tasks,
        db=db,
        usuario=principal,
    )


@router.post("/facturas/{factura_id}/enviar", response_model=FacturaOut)
def v1_enviar_sifen(
    factura_id: int,
    cert_password: str = "",
    request: Request = None,
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:write")),
):
    return facturas_router.enviar_a_sifen(
        factura_id=factura_id,
        cert_password=cert_password,
        request=request,
        background_tasks=background_tasks,
        db=db,
        usuario=principal,
    )


@router.post("/facturas/{factura_id}/cancelar")
def v1_cancelar_factura(
    factura_id: int,
    body: facturas_router.MotivoCancelacion,
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:write")),
):
    return facturas_router.cancelar_factura(
        factura_id=factura_id,
        body=body,
        background_tasks=background_tasks,
        db=db,
        usuario=principal,
    )


@router.post("/facturas/{factura_id}/consultar-sifen", response_model=dict)
def v1_consultar_sifen(
    factura_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.consultar_sifen(factura_id=factura_id, db=db, usuario=principal)


@router.get("/ruc/{ruc}")
def v1_consultar_ruc(
    ruc: str,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("facturas:read")),
):
    return facturas_router.consultar_ruc(ruc=ruc, db=db, usuario=principal)


# ---------------------------------------------------------------------------
# Clientes v1
# ---------------------------------------------------------------------------
@router.get("/clientes", response_model=list[ClienteOut])
def v1_listar_clientes(
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("clientes:read")),
):
    return clientes_router.listar_clientes(db=db, usuario=principal)


@router.get("/clientes/{ruc}", response_model=ClienteOut)
def v1_obtener_cliente(
    ruc: str,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("clientes:read")),
):
    return clientes_router.obtener_cliente_por_ruc(ruc=ruc, db=db, usuario=principal)


@router.post("/clientes", response_model=ClienteOut)
def v1_upsert_cliente(
    body: ClienteCreate,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("clientes:write")),
):
    return clientes_router.crear_o_actualizar_cliente(body=body, db=db, usuario=principal)


# ---------------------------------------------------------------------------
# Productos v1
# ---------------------------------------------------------------------------
@router.get("/productos", response_model=list[ProductoOut])
def v1_listar_productos(
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("productos:read")),
):
    return productos_router.listar_productos(db=db, usuario=principal)


@router.get("/productos/{sku}", response_model=ProductoOut)
def v1_obtener_producto(
    sku: str,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("productos:read")),
):
    return productos_router.obtener_producto(sku=sku, db=db, usuario=principal)


@router.post("/productos", response_model=ProductoOut, status_code=201)
def v1_crear_producto(
    body: ProductoCreate,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("productos:write")),
):
    return productos_router.crear_producto(body=body, db=db, usuario=principal)


@router.patch("/productos/{producto_id}", response_model=ProductoOut)
def v1_actualizar_producto(
    producto_id: int,
    body: ProductoUpdate,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("productos:write")),
):
    return productos_router.actualizar_producto(id=producto_id, body=body, db=db, usuario=principal)


# ---------------------------------------------------------------------------
# Webhooks v1
# ---------------------------------------------------------------------------
@router.get("/webhooks", response_model=list[WebhookOut])
def v1_listar_webhooks(
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.listar_webhooks(db=db, principal=principal)


@router.post("/webhooks", response_model=WebhookCreatedOut, status_code=201)
def v1_crear_webhook(
    body: WebhookCreate,
    request: Request,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.crear_webhook(body=body, request=request, db=db, principal=principal)


@router.put("/webhooks/{webhook_id}", response_model=WebhookOut)
def v1_actualizar_webhook(
    webhook_id: int,
    body: WebhookUpdate,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.actualizar_webhook(webhook_id=webhook_id, body=body, db=db, principal=principal)


@router.delete("/webhooks/{webhook_id}", status_code=204)
def v1_eliminar_webhook(
    webhook_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.eliminar_webhook(webhook_id=webhook_id, db=db, principal=principal)


@router.post("/webhooks/{webhook_id}/test", response_model=WebhookDeliveryOut)
def v1_probar_webhook(
    webhook_id: int,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.probar_webhook(webhook_id=webhook_id, db=db, principal=principal)


@router.get("/webhooks/{webhook_id}/deliveries", response_model=list[WebhookDeliveryOut])
def v1_listar_deliveries(
    webhook_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
    principal: Usuario | ApiPrincipal = Depends(require_scope("webhooks:manage")),
):
    return webhooks_router.listar_deliveries(webhook_id=webhook_id, limit=limit, db=db, principal=principal)


# ---------------------------------------------------------------------------
# Manual HTML para desarrolladores
# ---------------------------------------------------------------------------
@router.get("/docs/manual", response_class=HTMLResponse)
def v1_manual_html(
    download: bool = False,
    principal: Usuario | ApiPrincipal = Depends(get_current_user),
):
    """Devuelve el Manual Técnico HTML interactivo para desarrolladores integradores."""
    candidates = [
        Path("/app/MANUAL_INTEGRACION_DESARROLLADORES.html"),
        Path(__file__).resolve().parents[3] / "MANUAL_INTEGRACION_DESARROLLADORES.html",
    ]
    manual_path = next((p for p in candidates if p.exists()), None)
    if not manual_path:
        raise HTTPException(404, "Manual HTML de integración no encontrado en el servidor")
    headers = {}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="MANUAL_INTEGRACION_DESARROLLADORES.html"'
    return HTMLResponse(content=manual_path.read_text(encoding="utf-8"), headers=headers)
