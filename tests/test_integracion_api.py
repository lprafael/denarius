"""
Suite de pruebas automatizadas para la API de Integración Denarius Connect (v1).
Ejecutar: py -3.14 denarius/tests/test_integracion_api.py
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sys
import tempfile
from pathlib import Path

# Configurar entorno aislado SQLite ANTES de importar la app
_tmp_dir = tempfile.mkdtemp(prefix="denarius_api_test_")
_db_path = Path(_tmp_dir) / "test_integracion.db"
os.environ["DENARIUS_DATABASE_URL"] = f"sqlite:///{_db_path.as_posix()}"
os.environ["DENARIUS_JWT_SECRET"] = "test-secret-super-seguro-para-suite-integracion-2026"
os.environ["DENARIUS_RATE_LIMIT_PER_MINUTE"] = "120"

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Empresa, Emisor, Usuario, Webhook  # noqa: E402
from app.security import (  # noqa: E402
    cifrar_secreto,
    crear_access_token,
    descifrar_secreto,
    hash_password,
)
from app.webhooks import entregar_webhook_individual, firmar_payload_webhook  # noqa: E402


def _seed_empresa_y_admin() -> tuple[int, str]:
    db = SessionLocal()
    try:
        emp = Empresa(nombre="Empresa Integracion SA", estado="activo")
        db.add(emp)
        db.flush()

        emisor = Emisor(
            empresa_id=emp.id,
            ruc_con_dv="80012345-6",
            razon_social="EMPRESA INTEGRACION S.A.",
            direccion="Av. España 1234",
            num_tim="12345678",
            d_est="001",
            d_pun_exp="001",
            d_fe_ini_t="2024-01-01",
            ultimo_num_doc=10,
            id_csc="0001",
            csc_secreto="ABCD0000000000000000000000000000",
        )
        db.add(emisor)

        admin = Usuario(
            empresa_id=emp.id,
            email="admin@integracion.com.py",
            nombre="Admin Integracion",
            password_hash=hash_password("Admin1234!"),
            rol="empresa_admin",
            activo=True,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

        jwt_token = crear_access_token(admin.id)
        return emp.id, jwt_token
    finally:
        db.close()


def run_all_tests() -> None:
    empresa_id, admin_jwt = _seed_empresa_y_admin()
    client = TestClient(app)
    jwt_headers = {"Authorization": f"Bearer {admin_jwt}"}

    # 1. Cifrado de contraseña de certificado
    secreto_orig = "MiClaveCertificadoP12!#"
    cifrado = cifrar_secreto(secreto_orig)
    assert cifrado and cifrado != secreto_orig
    assert descifrar_secreto(cifrado) == secreto_orig
    print("[PASS] Cifrado/descifrado Fernet de secretos de certificado")

    # 2. Creación, listado, rotación y revocación de API Keys
    r_create = client.post(
        "/api/api-keys",
        json={
            "nombre": "ERP Odoo Produccion",
            "scopes": ["facturas:read", "facturas:write", "clientes:read", "clientes:write", "webhooks:manage"],
            "expires_in_days": 90,
        },
        headers=jwt_headers,
    )
    assert r_create.status_code == 201, r_create.text
    key_data = r_create.json()
    raw_key = key_data["api_key"]
    assert raw_key.startswith("dnk_live_")
    assert key_data["prefijo"] == raw_key[:16]

    r_list = client.get("/api/api-keys", headers=jwt_headers)
    assert r_list.status_code == 200
    assert "api_key" not in r_list.json()[0]  # Nunca exponer la clave completa en el listado

    # API Key NO puede administrar otras API Keys
    r_forbidden_admin = client.get("/api/api-keys", headers={"X-API-Key": raw_key})
    assert r_forbidden_admin.status_code == 403
    print("[PASS] CRUD de API Keys y bloqueo de endpoints administrativos")

    # 3. Autenticación con X-API-Key y Bearer dnk_... en /api/v1/status
    r_status = client.get("/api/v1/status", headers={"X-API-Key": raw_key})
    assert r_status.status_code == 200, r_status.text
    st = r_status.json()
    assert st["ok"] is True
    assert st["auth_mode"] == "api_key"
    assert st["empresa_id"] == empresa_id
    assert st["emisor_ruc"] == "80012345-6"
    assert "X-RateLimit-Limit" in r_status.headers
    assert "X-RateLimit-Remaining" in r_status.headers

    r_status_bearer = client.get("/api/v1/status", headers={"Authorization": f"Bearer {raw_key}"})
    assert r_status_bearer.status_code == 200
    print("[PASS] Autenticación dual X-API-Key y Bearer dnk_ en /api/v1/status + headers RateLimit")

    # 4. Control de scopes: clave solo lectura no puede emitir facturas
    r_ro = client.post(
        "/api/api-keys",
        json={"nombre": "BI Solo Lectura", "scopes": ["facturas:read"]},
        headers=jwt_headers,
    )
    ro_key = r_ro.json()["api_key"]
    assert client.get("/api/v1/facturas", headers={"X-API-Key": ro_key}).status_code == 200

    payload_factura = {
        "external_id": "ERP-ORD-9001",
        "receptor_ruc": "4567890",
        "receptor_dv": "1",
        "receptor_nombre": "CLIENTE EXTERNO S.A.",
        "receptor_dir": "Calle Palma 500",
        "firmar": False,
        "enviar_sifen": False,
        "lineas": [
            {
                "d_cod_int": "PROD-01",
                "d_des_pro_ser": "Servicio de Consultoría",
                "d_cant_pro_ser": 2,
                "d_p_uni_pro_ser": 110000,
                "d_tasa_iva": 10,
            }
        ],
    }
    r_ro_post = client.post(
        "/api/v1/facturas",
        json=payload_factura,
        headers={"X-API-Key": ro_key, "Idempotency-Key": "idem-ro-1"},
    )
    assert r_ro_post.status_code == 403
    print("[PASS] Control estricto de scopes (facturas:read bloqueado en POST)")

    # 5. Emisión idempotente de factura con external_id + consultas por CDC, external_id, XML y KuDE
    api_headers = {"X-API-Key": raw_key, "Idempotency-Key": "erp-order-9001-attempt"}
    r_f1 = client.post("/api/v1/facturas", json=payload_factura, headers=api_headers)
    assert r_f1.status_code == 201, r_f1.text
    f1 = r_f1.json()
    assert f1["numero_documento"] == 11
    assert f1["external_id"] == "ERP-ORD-9001"
    assert f1["idempotency_key"] == "erp-order-9001-attempt"
    assert f1["d_tot_gral_ope"] == 220000
    assert len(f1["cdc"]) == 44

    # Reintento con el mismo Idempotency-Key -> devuelve la misma factura sin incrementar correlativo
    r_f2 = client.post("/api/v1/facturas", json=payload_factura, headers=api_headers)
    assert r_f2.status_code == 201, r_f2.text
    f2 = r_f2.json()
    assert f2["id"] == f1["id"]
    assert f2["cdc"] == f1["cdc"]
    assert f2["numero_documento"] == 11

    # Búsquedas por CDC, external_id, XML y KuDE
    assert client.get(f"/api/v1/facturas/by-cdc/{f1['cdc']}", headers={"X-API-Key": raw_key}).status_code == 200
    r_ext = client.get("/api/v1/facturas/by-external-id/ERP-ORD-9001", headers={"X-API-Key": raw_key})
    assert r_ext.status_code == 200
    assert r_ext.json()["cdc"] == f1["cdc"]

    r_xml = client.get(f"/api/v1/facturas/{f1['id']}/xml", headers={"X-API-Key": raw_key})
    assert r_xml.status_code == 200 and "<rDE" in r_xml.text

    r_kude = client.get(f"/api/v1/facturas/{f1['id']}/kude", headers={"X-API-Key": raw_key})
    assert r_kude.status_code == 200 and "text/html" in r_kude.headers["content-type"]
    print("[PASS] Emisión idempotente, búsqueda por CDC/external_id, XML y KuDE")

    # 6. Webhooks: creación, firma HMAC-SHA256 verificable y registro de entrega
    r_wh = client.post(
        "/api/v1/webhooks",
        json={
            "url": "https://erp.ejemplo.com/hooks/denarius",
            "evento": "factura.creada",
            "descripcion": "Notificar nuevas facturas al ERP",
        },
        headers={"X-API-Key": raw_key},
    )
    assert r_wh.status_code == 201, r_wh.text
    wh_data = r_wh.json()
    wh_secret = wh_data["secreto"]
    assert wh_secret.startswith("whsec_")

    captured: dict = {}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = request.content
        return httpx.Response(200, json={"received": True})

    db = SessionLocal()
    try:
        wh_obj = db.query(Webhook).filter(Webhook.id == wh_data["id"]).first()
        delivery = entregar_webhook_individual(
            db,
            wh_obj,
            "factura.creada",
            {"factura_id": f1["id"], "cdc": f1["cdc"]},
            max_retries=1,
            transport=httpx.MockTransport(mock_handler),
        )
        assert delivery.success is True
        assert delivery.status_code == 200
    finally:
        db.close()

    # Verificar firma HMAC-SHA256 exactamente como lo haría el sistema externo
    sig_header = captured["headers"]["x-denarius-signature"]
    ts_header = captured["headers"]["x-denarius-timestamp"]
    expected_sig = firmar_payload_webhook(captured["body"], wh_secret, ts_header)
    assert hmac.compare_digest(sig_header, expected_sig)

    r_delivs = client.get(f"/api/v1/webhooks/{wh_data['id']}/deliveries", headers={"X-API-Key": raw_key})
    assert r_delivs.status_code == 200 and len(r_delivs.json()) == 1
    print("[PASS] Webhooks CRUD, firma HMAC-SHA256 y log de entregas")

    # 7. Cabeceras de seguridad OWASP y Manual HTML
    assert r_status.headers.get("x-content-type-options") == "nosniff"
    assert r_status.headers.get("x-frame-options") == "DENY"
    assert r_status.headers.get("x-request-id")
    assert "no-store" in r_list.headers.get("cache-control", "")

    r_manual = client.get("/api/v1/docs/manual", headers={"X-API-Key": raw_key})
    assert r_manual.status_code == 200
    assert "text/html" in r_manual.headers.get("content-type", "")
    assert "Denarius Connect" in r_manual.text
    print("[PASS] Cabeceras OWASP, no-store en endpoints sensibles y entrega de Manual HTML")

    # 8. Protección anti-SSRF en Webhooks
    for ssrf_url in (
        "http://127.0.0.1:8080/hook",
        "http://localhost/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.50/internal",
        "http://10.0.0.5/hook",
    ):
        r_ssrf = client.post(
            "/api/v1/webhooks",
            json={"url": ssrf_url, "evento": "factura.creada"},
            headers={"X-API-Key": raw_key},
        )
        assert r_ssrf.status_code == 400, f"SSRF no bloqueado para {ssrf_url}: {r_ssrf.status_code}"
    print("[PASS] Protección anti-SSRF en Webhooks (loopback, localhost, RFC1918, metadata)")

    # 9. Lista blanca de IPs (allowed_ips / CIDR) en API Keys
    r_ip_key = client.post(
        "/api/api-keys",
        json={
            "nombre": "ERP IP Fija",
            "scopes": ["facturas:read"],
            "allowed_ips": ["200.10.20.30", "190.128.0.0/16"],
        },
        headers=jwt_headers,
    )
    assert r_ip_key.status_code == 201, r_ip_key.text
    ip_key = r_ip_key.json()["api_key"]
    assert client.get(
        "/api/v1/status",
        headers={"X-API-Key": ip_key, "X-Forwarded-For": "200.10.20.30"},
    ).status_code == 200
    assert client.get(
        "/api/v1/status",
        headers={"X-API-Key": ip_key, "X-Forwarded-For": "190.128.44.5"},
    ).status_code == 200
    assert client.get(
        "/api/v1/status",
        headers={"X-API-Key": ip_key, "X-Forwarded-For": "198.51.100.99"},
    ).status_code == 403
    print("[PASS] Lista blanca de IPs / CIDR por API Key")

    # 10. Rotación y revocación de API Key
    r_rot = client.post(f"/api/api-keys/{key_data['id']}/rotar", headers=jwt_headers)
    assert r_rot.status_code == 200
    new_key = r_rot.json()["api_key"]
    assert new_key != raw_key
    # Clave anterior debe fallar con 401
    assert client.get("/api/v1/status", headers={"X-API-Key": raw_key}).status_code == 401
    # Nueva clave debe funcionar
    assert client.get("/api/v1/status", headers={"X-API-Key": new_key}).status_code == 200
    # Revocar nueva clave
    assert client.delete(f"/api/api-keys/{r_rot.json()['id']}", headers=jwt_headers).status_code == 204
    assert client.get("/api/v1/status", headers={"X-API-Key": new_key}).status_code == 401
    print("[PASS] Rotación y revocación inmediata de API Keys")

    print("\n=== TODAS LAS PRUEBAS DE INTEGRACIÓN Y SEGURIDAD PASARON EXITOSAMENTE ===")


if __name__ == "__main__":
    run_all_tests()
