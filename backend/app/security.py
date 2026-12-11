from __future__ import annotations

import base64
import hashlib
import ipaddress
import bcrypt
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import ApiKey, AuditLog, Usuario, Empresa, EquipoAutorizado


bearer = HTTPBearer(auto_error=False)
API_KEY_PREFIX = "dnk_live_"

# Scopes válidos para API Keys
VALID_API_SCOPES = {
    "*",
    "facturas:read",
    "facturas:write",
    "clientes:read",
    "clientes:write",
    "productos:read",
    "productos:write",
    "webhooks:manage",
}


@dataclass
class ApiPrincipal:
    """Representa un cliente externo autenticado mediante API Key."""
    id: int | None
    empresa_id: int
    email: str
    nombre: str
    rol: str = "api_client"
    activo: bool = True
    auth_mode: str = "api_key"
    api_key_id: int | None = None
    scopes: set[str] = field(default_factory=set)


# ---------------------------------------------------------------------------
# Cifrado simétrico de secretos (ej. contraseña de certificado .p12)
# ---------------------------------------------------------------------------
def _get_fernet() -> Fernet:
    raw = (settings.encryption_key or settings.jwt_secret).encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
    return Fernet(key)


def cifrar_secreto(texto: str) -> str:
    if not texto:
        return ""
    return _get_fernet().encrypt(texto.encode("utf-8")).decode("utf-8")


def descifrar_secreto(token: str) -> str:
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


# ---------------------------------------------------------------------------
# Generación y verificación de API Keys
# ---------------------------------------------------------------------------
def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generar_api_key() -> tuple[str, str, str]:
    """Retorna (raw_key, prefijo_visible, sha256_hash)."""
    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    prefijo = raw_key[:16]
    return raw_key, prefijo, hash_api_key(raw_key)

# Segundos de bloqueo por intentos fallidos
LOCK_MINUTES = 15
MAX_INTENTOS = 5


# ---------------------------------------------------------------------------
# Contraseñas con bcrypt
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()

# Alias de compatibilidad
get_password_hash = hash_password


def verificar_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------
def _crear_token(sub: str, tipo: str, expire_delta: timedelta) -> str:
    ahora = datetime.now(timezone.utc)
    payload = {
        "sub": sub,
        "tipo": tipo,
        "iat": ahora,
        "exp": ahora + expire_delta,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def crear_access_token(usuario_id: int) -> str:
    return _crear_token(
        str(usuario_id),
        "access",
        timedelta(minutes=settings.jwt_access_expire_minutes),
    )


def crear_refresh_token() -> str:
    return secrets.token_urlsafe(64)


def decodificar_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError as e:
        raise HTTPException(status_code=401, detail=f"Token inválido: {e}") from e


# ---------------------------------------------------------------------------
# Autenticación
# ---------------------------------------------------------------------------
def autenticar_usuario(db: Session, email: str, password: str) -> Usuario:
    usr = db.query(Usuario).filter(Usuario.email == email).first()
    if not usr:
        raise HTTPException(401, "Credenciales inválidas")
    if not usr.activo:
        raise HTTPException(403, "Usuario deshabilitado")
    # Verificar bloqueo temporal
    if usr.bloqueado_hasta and usr.bloqueado_hasta > datetime.now(timezone.utc).replace(tzinfo=None):
        raise HTTPException(423, f"Cuenta bloqueada temporalmente. Intente después de {usr.bloqueado_hasta.isoformat()}")
    if not verificar_password(password, usr.password_hash):
        usr.intentos_fallidos += 1
        if usr.intentos_fallidos >= MAX_INTENTOS:
            usr.bloqueado_hasta = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=LOCK_MINUTES)
            usr.intentos_fallidos = 0
        db.commit()
        raise HTTPException(401, "Credenciales inválidas")
    # Login exitoso: resetear contadores
    usr.intentos_fallidos = 0
    usr.bloqueado_hasta = None
    db.commit()
    return usr


def iniciar_sesion(db: Session, usr: Usuario) -> tuple[str, str]:
    access = crear_access_token(usr.id)
    refresh = crear_refresh_token()
    usr.refresh_token = refresh
    usr.refresh_token_expira_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        days=settings.jwt_refresh_expire_days
    )
    db.commit()
    return access, refresh


# ---------------------------------------------------------------------------
# Dependency: usuario autenticado actual (JWT o API Key)
# ---------------------------------------------------------------------------
def _ip_esta_permitida(client_ip: str, allowed_ips_csv: str) -> bool:
    entries = [e.strip() for e in (allowed_ips_csv or "").split(",") if e.strip()]
    if not entries:
        return True
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in entries:
        try:
            net = ipaddress.ip_network(entry, strict=False)
            if addr in net:
                return True
        except ValueError:
            continue
    return False


def _extraer_client_ip(request: Request | None) -> str:
    if not request:
        return ""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else ""


def _autenticar_api_key(db: Session, raw_key: str, client_ip: str = "") -> ApiPrincipal:
    clean_key = raw_key.strip()
    key_hash = hash_api_key(clean_key)
    api_key = db.query(ApiKey).filter(ApiKey.key_hash == key_hash).first()
    if not api_key or not api_key.activo:
        registrar_audit(
            db,
            accion="api_key_invalida",
            entidad="api_key",
            detalle=f"prefijo:{clean_key[:12]}",
            ip=client_ip,
        )
        raise HTTPException(status_code=401, detail="API Key inválida o revocada")

    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    if api_key.expires_at and api_key.expires_at < ahora:
        registrar_audit(
            db,
            accion="api_key_expirada",
            empresa_id=api_key.empresa_id,
            entidad="api_key",
            entidad_id=str(api_key.id),
            ip=client_ip,
        )
        raise HTTPException(status_code=401, detail="API Key expirada")

    if api_key.allowed_ips and not _ip_esta_permitida(client_ip, api_key.allowed_ips):
        registrar_audit(
            db,
            accion="api_key_ip_bloqueada",
            empresa_id=api_key.empresa_id,
            entidad="api_key",
            entidad_id=str(api_key.id),
            detalle=f"ip_rechazada:{client_ip}",
            ip=client_ip,
        )
        raise HTTPException(
            status_code=403,
            detail="Dirección IP no autorizada para esta API Key",
        )

    empresa = db.query(Empresa).filter(Empresa.id == api_key.empresa_id).first()
    if not empresa or empresa.estado == "inactivo":
        raise HTTPException(status_code=403, detail="Empresa inactiva o no habilitada")

    api_key.last_used_at = ahora
    db.commit()

    scopes = {s.strip() for s in (api_key.scopes or "").split(",") if s.strip()}
    return ApiPrincipal(
        id=api_key.created_by_user_id,
        empresa_id=api_key.empresa_id,
        email=f"apikey:{api_key.prefijo}",
        nombre=api_key.nombre,
        rol="api_client",
        activo=True,
        auth_mode="api_key",
        api_key_id=api_key.id,
        scopes=scopes,
    )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> Usuario | ApiPrincipal:
    client_ip = _extraer_client_ip(request)
    # 1. Autenticación por API Key (header X-API-Key o Bearer dnk_...)
    if x_api_key:
        return _autenticar_api_key(db, x_api_key, client_ip)
    if credentials and credentials.scheme.lower() == "bearer" and credentials.credentials.startswith("dnk_"):
        return _autenticar_api_key(db, credentials.credentials, client_ip)

    # 2. Autenticación estándar por JWT
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Token o X-API-Key requerido")
    payload = decodificar_access_token(credentials.credentials)
    usuario_id = int(payload.get("sub", 0))
    usr = db.query(Usuario).filter(Usuario.id == usuario_id).first()
    if not usr or not usr.activo:
        raise HTTPException(status_code=401, detail="Usuario inválido o inactivo")
    return usr


def require_scope(scope: str):
    """Dependency que valida permisos para API Keys; usuarios JWT mantienen su control por rol."""
    def _checker(principal: Usuario | ApiPrincipal = Depends(get_current_user)):
        if isinstance(principal, ApiPrincipal):
            if "*" not in principal.scopes and scope not in principal.scopes:
                raise HTTPException(
                    status_code=403,
                    detail=f"La API Key no posee el permiso requerido: '{scope}'",
                )
        return principal

    return _checker


def get_admin_user(usr: Usuario | ApiPrincipal = Depends(get_current_user)) -> Usuario:
    if isinstance(usr, ApiPrincipal):
        raise HTTPException(
            status_code=403,
            detail="Esta operación administrativa requiere sesión de usuario administrador (JWT), no API Key.",
        )
    r = str(usr.rol).lower()
    # Log para auditoría inmediata en la terminal
    print(f"AUTH CHECK: {usr.email} (Rol detectado: {r})")
    
    if "admin" in r or "superadmin" in r:
        return usr
        
    raise HTTPException(
        status_code=403, 
        detail=f"Se requiere rol administrador. Tu rol actual es: {usr.rol}"
    )


# ---------------------------------------------------------------------------
# Escritura de auditoría
# ---------------------------------------------------------------------------
def registrar_audit(
    db: Session,
    *,
    accion: str,
    empresa_id: int | None = None,
    usuario_id: int | None = None,
    entidad: str = "",
    entidad_id: str = "",
    detalle: str = "",
    ip: str = "",
) -> None:
    log = AuditLog(
        empresa_id=empresa_id,
        usuario_id=usuario_id,
        accion=accion,
        entidad=entidad,
        entidad_id=entidad_id,
        detalle=detalle,
        ip=ip,
    )
    db.add(log)
    db.commit()


# ---------------------------------------------------------------------------
# Verificación de Equipos
# ---------------------------------------------------------------------------
def verificar_equipo(
    db: Session, 
    usuario: Usuario, 
    device_id: str | None, 
    request: Request
) -> bool:
    """
    Verifica si el equipo está autorizado.
    Si no está autorizado y el usuario/empresa tiene restricción, lanza HTTPException 403.
    Si no existe registro del equipo, lo crea como 'pendiente' (autorizado=False).
    """
    # 1. Obtener la empresa para ver si tiene restricción global
    empresa = db.query(Empresa).filter(Empresa.id == usuario.empresa_id).first()
    
    # 2. Si ni la empresa ni el usuario tienen restricción, permitir acceso
    if not empresa.restriccion_equipos and not usuario.restriccion_equipo:
        return True

    # 3. Si hay restricción pero no se envió device_id, bloquear
    if not device_id:
        raise HTTPException(
            status_code=403, 
            detail="Este usuario requiere inicio de sesión desde un equipo autorizado, pero no se detectó el identificador del equipo."
        )

    # 4. Buscar el equipo en la base de datos
    equipo = db.query(EquipoAutorizado).filter(
        EquipoAutorizado.usuario_id == usuario.id,
        EquipoAutorizado.device_id == device_id
    ).first()

    if not equipo:
        # Registrar como nuevo equipo pendiente de autorización
        nuevo_equipo = EquipoAutorizado(
            usuario_id=usuario.id,
            device_id=device_id,
            descripcion="Solicitud de Acceso",
            ip_registro=request.client.host if request.client else "",
            user_agent=request.headers.get("user-agent", ""),
            autorizado=False
        )
        db.add(nuevo_equipo)
        db.commit()
        raise HTTPException(
            status_code=403, 
            detail="Este equipo no está autorizado. Se ha enviado una solicitud de habilitación al administrador de su empresa."
        )

    if not equipo.autorizado:
        raise HTTPException(
            status_code=403, 
            detail="Su solicitud de acceso para este equipo aún está pendiente de aprobación."
        )

    return True

