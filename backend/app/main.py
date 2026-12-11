from __future__ import annotations

import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.config import settings
from app.database import Base, engine
from app.rate_limit import RateLimitMiddleware
from app.security_headers import SecurityHardeningMiddleware
from app.routers import (
    auth, emisor, facturas, usuarios, certificados, eventos,
    inutilizacion, auditoria, empresas, docs, clientes, equipos,
    productos, compras, analitica, presupuestos, geo, lotes,
    api_keys, webhooks, integracion_v1
)

logger = logging.getLogger("denarius.security")

# Advertencia explícita si se despliega en producción con secretos por defecto
if settings.sifen_ambiente == "prod" and (
    "CAMBIAR_EN_PRODUCCION" in settings.jwt_secret or len(settings.jwt_secret) < 32
):
    logger.warning(
        "SEGURIDAD CRÍTICA: DENARIUS_JWT_SECRET usa un valor débil o por defecto en ambiente 'prod'. "
        "Configure un secreto aleatorio de al menos 32 caracteres."
    )

# Crear tablas al inicio
Base.metadata.create_all(bind=engine)

# Migraciones automáticas seguras para PostgreSQL
try:
    with engine.begin() as conn:
        if "postgresql" in str(engine.url):
            # Empresa
            conn.execute(text("ALTER TABLE empresa ALTER COLUMN logo_url TYPE TEXT;"))
            conn.execute(text("ALTER TABLE empresa ADD COLUMN IF NOT EXISTS max_equipos INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE empresa ADD COLUMN IF NOT EXISTS restriccion_equipos BOOLEAN DEFAULT FALSE;"))
            conn.execute(text("ALTER TABLE empresa ADD COLUMN IF NOT EXISTS email_admin VARCHAR(255) DEFAULT '';"))
            conn.execute(text("ALTER TABLE empresa ADD COLUMN IF NOT EXISTS plantilla_kude VARCHAR(64) DEFAULT 'kude_ticket.html';"))
            conn.execute(text("ALTER TABLE empresa ADD COLUMN IF NOT EXISTS texto_pie_presupuesto TEXT DEFAULT '';"))

            # Factura
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS lote_id INTEGER;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS cdc_asociado VARCHAR(64) DEFAULT '';"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS tipo_doc_asociado INTEGER DEFAULT 1;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS motivo_emision_nc INTEGER DEFAULT 1;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS timbrado_doc_asociado VARCHAR(16) DEFAULT '';"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS numero_doc_asociado VARCHAR(32) DEFAULT '';"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS fecha_doc_asociado VARCHAR(16) DEFAULT '';"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS moneda VARCHAR(8) DEFAULT 'PYG';"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS tipo_cambio FLOAT DEFAULT 1.0;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS condicion_tipo_cambio INTEGER DEFAULT 1;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS descuento_global INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS anticipo_global INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS redondeo INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128);"))
            conn.execute(text("ALTER TABLE factura ADD COLUMN IF NOT EXISTS external_id VARCHAR(128);"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS _factura_empresa_idempotency_uc "
                    "ON factura (empresa_id, idempotency_key) WHERE idempotency_key IS NOT NULL;"
                )
            )

            # ApiKey
            conn.execute(text("ALTER TABLE api_key ADD COLUMN IF NOT EXISTS allowed_ips VARCHAR(512) DEFAULT '';"))

            # FacturaLinea
            conn.execute(text("ALTER TABLE factura_linea ADD COLUMN IF NOT EXISTS d_desc_item INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE factura_linea ADD COLUMN IF NOT EXISTS d_porc_des_it FLOAT DEFAULT 0.0;"))
            conn.execute(text("ALTER TABLE factura_linea ADD COLUMN IF NOT EXISTS d_inf_item VARCHAR(255) DEFAULT '';"))

            # GeoBarrio
            conn.execute(text("ALTER TABLE geo_barrio ADD COLUMN IF NOT EXISTS codigo_barrio INTEGER DEFAULT 0;"))
            conn.execute(text("ALTER TABLE geo_barrio ADD COLUMN IF NOT EXISTS ciudad_id INTEGER;"))
            conn.execute(text("ALTER TABLE geo_barrio ADD COLUMN IF NOT EXISTS distrito_id INTEGER;"))
            conn.execute(text("ALTER TABLE geo_barrio ADD COLUMN IF NOT EXISTS departamento_id INTEGER;"))
except Exception as e:
    print(f"[DB Migration Warning] {e}")

app = FastAPI(
    title=settings.app_name,
    version="2.1.0",
    description="Sistema de Facturación Electrónica SIFEN / e-Kuatia Paraguay · API de Integración Denarius Connect v1",
    contact={"name": "Soporte Denarius", "email": "soporte@empresa.com.py"},
    license_info={"name": "Privado"},
    docs_url="/docs" if settings.expose_openapi_docs else None,
    redoc_url="/redoc" if settings.expose_openapi_docs else None,
    openapi_url="/openapi.json" if settings.expose_openapi_docs else None,
)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip() and o.strip() != "*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=bool(origins),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-API-Key",
        "Idempotency-Key",
        "X-Request-ID",
    ],
)
app.add_middleware(SecurityHardeningMiddleware)
app.add_middleware(RateLimitMiddleware)

app.include_router(auth.router)
app.include_router(emisor.router)
app.include_router(facturas.router)
app.include_router(usuarios.router)
app.include_router(certificados.router)
app.include_router(eventos.router)
app.include_router(inutilizacion.router)
app.include_router(auditoria.router)
app.include_router(empresas.router)
app.include_router(docs.router)
app.include_router(clientes.router)
app.include_router(equipos.router)
app.include_router(productos.router)
app.include_router(compras.router)
app.include_router(analitica.router)
app.include_router(presupuestos.router)
app.include_router(geo.router)
app.include_router(lotes.router)
app.include_router(api_keys.router)
app.include_router(webhooks.router)
app.include_router(integracion_v1.router)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "nombre": settings.app_name,
        "version": "2.1.0",
        "api_integracion": "v1",
        "sifen_ambiente": settings.sifen_ambiente,
    }
