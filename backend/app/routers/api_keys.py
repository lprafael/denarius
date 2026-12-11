from __future__ import annotations

import ipaddress
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ApiKey, Usuario
from app.schemas import ApiKeyCreate, ApiKeyCreatedOut, ApiKeyOut
from app.security import (
    VALID_API_SCOPES,
    generar_api_key,
    get_admin_user,
    registrar_audit,
)

router = APIRouter(prefix="/api/api-keys", tags=["api-keys"])


def _validar_scopes(scopes: list[str]) -> str:
    if not scopes:
        raise HTTPException(400, "Debe especificar al menos un scope")
    invalidos = [s for s in scopes if s not in VALID_API_SCOPES]
    if invalidos:
        raise HTTPException(
            400,
            f"Scopes inválidos: {', '.join(invalidos)}. Válidos: {', '.join(sorted(VALID_API_SCOPES))}",
        )
    # Eliminar duplicados manteniendo orden
    unicos = list(dict.fromkeys(scopes))
    return ",".join(unicos)


def _validar_allowed_ips(allowed_ips: list[str]) -> str:
    if not allowed_ips:
        return ""
    normalizadas: list[str] = []
    for item in allowed_ips:
        val = item.strip()
        if not val:
            continue
        try:
            net = ipaddress.ip_network(val, strict=False)
            normalizadas.append(str(net))
        except ValueError as exc:
            raise HTTPException(400, f"IP o rango CIDR inválido en allowed_ips: '{val}'") from exc
    return ",".join(dict.fromkeys(normalizadas))


@router.get("", response_model=list[ApiKeyOut])
def listar_api_keys(
    db: Session = Depends(get_db),
    admin: Usuario = Depends(get_admin_user),
):
    """Lista las API Keys de la empresa (nunca devuelve la clave completa)."""
    return (
        db.query(ApiKey)
        .filter(ApiKey.empresa_id == admin.empresa_id)
        .order_by(ApiKey.id.desc())
        .all()
    )


@router.post("", response_model=ApiKeyCreatedOut, status_code=201)
def crear_api_key(
    body: ApiKeyCreate,
    request: Request,
    db: Session = Depends(get_db),
    admin: Usuario = Depends(get_admin_user),
):
    """Genera una nueva API Key para integraciones externas. La clave secreta solo se muestra una vez."""
    scopes_str = _validar_scopes(body.scopes)
    allowed_ips_str = _validar_allowed_ips(body.allowed_ips)
    raw_key, prefijo, key_hash = generar_api_key()

    expires_at = None
    if body.expires_in_days:
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=body.expires_in_days)

    ak = ApiKey(
        empresa_id=admin.empresa_id,
        nombre=body.nombre.strip(),
        prefijo=prefijo,
        key_hash=key_hash,
        scopes=scopes_str,
        allowed_ips=allowed_ips_str,
        activo=True,
        expires_at=expires_at,
        created_by_user_id=admin.id,
    )
    db.add(ak)
    db.commit()
    db.refresh(ak)

    ip = request.client.host if request.client else ""
    registrar_audit(
        db,
        accion="crear_api_key",
        empresa_id=admin.empresa_id,
        usuario_id=admin.id,
        entidad="api_key",
        entidad_id=str(ak.id),
        detalle=f"nombre:{ak.nombre} prefijo:{ak.prefijo} scopes:{ak.scopes}",
        ip=ip,
    )

    return ApiKeyCreatedOut(
        id=ak.id,
        empresa_id=ak.empresa_id,
        nombre=ak.nombre,
        prefijo=ak.prefijo,
        scopes=ak.scopes,
        allowed_ips=ak.allowed_ips,
        activo=ak.activo,
        expires_at=ak.expires_at,
        last_used_at=ak.last_used_at,
        created_at=ak.created_at,
        api_key=raw_key,
    )


@router.post("/{key_id}/rotar", response_model=ApiKeyCreatedOut)
def rotar_api_key(
    key_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: Usuario = Depends(get_admin_user),
):
    """Revoca la API Key actual y emite una nueva con el mismo nombre y permisos."""
    old = (
        db.query(ApiKey)
        .filter(ApiKey.id == key_id, ApiKey.empresa_id == admin.empresa_id)
        .first()
    )
    if not old:
        raise HTTPException(404, "API Key no encontrada")

    old.activo = False
    raw_key, prefijo, key_hash = generar_api_key()

    nueva = ApiKey(
        empresa_id=admin.empresa_id,
        nombre=old.nombre,
        prefijo=prefijo,
        key_hash=key_hash,
        scopes=old.scopes,
        allowed_ips=old.allowed_ips,
        activo=True,
        expires_at=old.expires_at,
        created_by_user_id=admin.id,
    )
    db.add(nueva)
    db.commit()
    db.refresh(nueva)

    ip = request.client.host if request.client else ""
    registrar_audit(
        db,
        accion="rotar_api_key",
        empresa_id=admin.empresa_id,
        usuario_id=admin.id,
        entidad="api_key",
        entidad_id=str(nueva.id),
        detalle=f"anterior_id:{old.id} nuevo_prefijo:{nueva.prefijo}",
        ip=ip,
    )

    return ApiKeyCreatedOut(
        id=nueva.id,
        empresa_id=nueva.empresa_id,
        nombre=nueva.nombre,
        prefijo=nueva.prefijo,
        scopes=nueva.scopes,
        allowed_ips=nueva.allowed_ips,
        activo=nueva.activo,
        expires_at=nueva.expires_at,
        last_used_at=nueva.last_used_at,
        created_at=nueva.created_at,
        api_key=raw_key,
    )


@router.delete("/{key_id}", status_code=204)
def revocar_api_key(
    key_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: Usuario = Depends(get_admin_user),
):
    """Revoca una API Key de forma inmediata."""
    ak = (
        db.query(ApiKey)
        .filter(ApiKey.id == key_id, ApiKey.empresa_id == admin.empresa_id)
        .first()
    )
    if not ak:
        raise HTTPException(404, "API Key no encontrada")
    ak.activo = False
    db.commit()

    ip = request.client.host if request.client else ""
    registrar_audit(
        db,
        accion="revocar_api_key",
        empresa_id=admin.empresa_id,
        usuario_id=admin.id,
        entidad="api_key",
        entidad_id=str(ak.id),
        detalle=f"prefijo:{ak.prefijo}",
        ip=ip,
    )
