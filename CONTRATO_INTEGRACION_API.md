# Contrato de Integración API — Denarius Connect (`v1`)

**Versión del contrato:** `1.0` (API `v1`)  
**Plataforma:** Denarius (by Aurelius) — Facturación Electrónica SIFEN / e-Kuatia Paraguay  
**Protocolo:** REST sobre HTTPS · JSON (`application/json; charset=utf-8`)  
**Documentación interactiva (OpenAPI/Swagger):** `<BASE_URL>/docs` y `<BASE_URL>/redoc`

---

## 1. Arquitectura y Flujo de Integración

Denarius actúa como motor fiscal y de comunicación con SIFEN (DNIT Paraguay), aislando cada empresa por `empresa_id` (multitenancy). Un sistema externo (ERP, POS, e-commerce, CRM) se conecta mediante **API Keys con permisos (scopes)**, emite comprobantes con **idempotencia**, y recibe actualizaciones asíncronas mediante **Webhooks firmados con HMAC-SHA256**.

```mermaid
sequenceDiagram
    participant ERP as Sistema Externo (ERP / POS)
    participant API as Denarius Connect (/api/v1)
    participant SIFEN as SIFEN / DNIT Paraguay

    ERP->>API: GET /api/v1/status (X-API-Key)
    API-->>ERP: 200 OK (emisor, certificado, scopes)

    ERP->>API: POST /api/v1/facturas (X-API-Key + Idempotency-Key + external_id)
    API->>API: Valida XSD + Bloquea correlativo + Genera CDC y QR
    API->>API: Firma XMLDSig con .p12 (clave cifrada en Denarius)
    API->>SIFEN: Envía DE (SOAP 1.2 + mTLS)
    SIFEN-->>API: Protocolo / Aprobado o Rechazado
    API-->>ERP: 201 Created (id, cdc, estado_envio, sifen_protocolo)
    API--)ERP: Webhook POST (X-Denarius-Signature: sha256=...)
```

---

## 2. Base URL y Versionado

| Ambiente | Base URL de ejemplo | Ambiente SIFEN |
| :--- | :--- | :--- |
| Desarrollo / Docker local | `http://localhost:8085/api/v1` | `test` |
| Homologación | `https://sandbox.tudominio.com/api/v1` | `test` |
| Producción | `https://api.tudominio.com/api/v1` | `prod` |

* Todas las integraciones externas deben apuntar exclusivamente a **`/api/v1`**.
* Los cambios retrocompatibles (campos opcionales nuevos en respuestas) no incrementan la versión mayor. Cambios incompatibles se publicarán bajo `/api/v2`.

---

## 3. Autenticación y Permisos (Scopes)

### 3.1 Emisión de API Keys (por el Administrador de la Empresa)
Un usuario con rol administrador autenticado con JWT genera y administra las claves desde:
* `POST /api/api-keys` — Crea una nueva API Key (`dnk_live_...`). **La clave completa se muestra una única vez.**
* `GET /api/api-keys` — Lista claves activas y revocadas (solo muestra `prefijo`, nunca el secreto).
* `POST /api/api-keys/{key_id}/rotar` — Revoca la clave anterior y emite una nueva con los mismos permisos.
* `DELETE /api/api-keys/{key_id}` — Revoca inmediatamente una clave.

### 3.2 Cómo autenticarse en cada petición
Enviar la API Key en el header `X-API-Key` (recomendado) o como Bearer token:

```http
X-API-Key: dnk_live_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```
o alternativamente:
```http
Authorization: Bearer dnk_live_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

### 3.3 Scopes disponibles

| Scope | Descripción |
| :--- | :--- |
| `*` | Acceso operativo completo sobre todos los endpoints `/api/v1` de la empresa |
| `facturas:read` | Listar y consultar facturas, XML, KuDE, estado SIFEN y consulta de RUC |
| `facturas:write` | Emitir, firmar, enviar a SIFEN y cancelar facturas |
| `clientes:read` | Listar y consultar clientes |
| `clientes:write` | Crear y actualizar clientes |
| `productos:read` | Listar y consultar productos |
| `productos:write` | Crear y actualizar productos |
| `webhooks:manage` | Crear, actualizar, probar, listar entregas y eliminar webhooks |

> **Nota de seguridad:** Las API Keys nunca pueden realizar acciones administrativas de plataforma (gestión de usuarios, empresas, certificados o creación de otras API Keys).

---

## 4. Idempotencia y Reintentos

Para evitar facturas duplicadas ante caídas de red o *timeouts*:
1. En `POST /api/v1/facturas`, envíe siempre el header **`Idempotency-Key`** (ej. UUID o `<sistema>-<id_venta>`, máximo 128 caracteres).
2. Opcionalmente envíe **`external_id`** en el cuerpo JSON con el identificador de la venta/pedido en su ERP.
3. Si Denarius recibe una segunda solicitud con el mismo `Idempotency-Key` para la misma empresa, **no genera un nuevo número ni CDC**; devuelve la factura ya creada.
4. La numeración secuencial del emisor está protegida con bloqueo transaccional (`SELECT ... FOR UPDATE`) en PostgreSQL para soportar solicitudes concurrentes sin colisiones.

---

## 5. Rate Limiting y Códigos de Error

### 5.1 Límites de tasa
Por defecto: **120 solicitudes por minuto** por API Key (configurable vía `DENARIUS_RATE_LIMIT_PER_MINUTE`).  
Todas las respuestas incluyen:

```http
X-RateLimit-Limit: 120
X-RateLimit-Remaining: 118
X-RateLimit-Reset: 1765475460
```

Si se excede el límite, Denarius responde **`429 Too Many Requests`** con `Retry-After` en segundos.

### 5.2 Formato estándar de errores

```json
{
  "detail": "Descripción legible del error"
}
```

| Código HTTP | Significado | Acción recomendada en el integrador |
| :--- | :--- | :--- |
| `200` / `201` / `204` | Operación exitosa | Procesar respuesta |
| `400` | Error de negocio o parámetro inválido | Corregir payload antes de reintentar |
| `401` | API Key ausente, inválida, revocada o expirada | Verificar credenciales / rotar clave |
| `403` | API Key sin el scope requerido o empresa inactiva | Verificar permisos de la clave |
| `404` | Recurso no encontrado en la empresa | Verificar ID, CDC o `external_id` |
| `422` | Error de validación de esquema o XSD SIFEN | Revisar `detail` / lista de errores |
| `429` | Límite de tasa excedido | Esperar `Retry-After` segundos y reintentar |
| `500` | Error interno o fallo en firma/comunicación | Reintentar con backoff usando el mismo `Idempotency-Key` |

---

## 6. Catálogo de Endpoints (`/api/v1`)

### 6.1 Verificar conexión y estado del emisor
`GET /api/v1/status`

**Respuesta (`200 OK`):**
```json
{
  "ok": true,
  "api_version": "v1",
  "sifen_ambiente": "test",
  "auth_mode": "api_key",
  "empresa_id": 1,
  "empresa_nombre": "Mi Empresa S.A.",
  "emisor_ruc": "80012345-6",
  "emisor_razon_social": "MI EMPRESA S.A.",
  "ultimo_num_doc": 42,
  "certificado_activo": true,
  "certificado_vence": "2027-05-10T00:00:00",
  "scopes": ["facturas:read", "facturas:write", "webhooks:manage"]
}
```

---

### 6.2 Emitir Factura Electrónica
`POST /api/v1/facturas` · Scope: `facturas:write`

**Headers:**
```http
X-API-Key: dnk_live_...
Idempotency-Key: erp-venta-2026-000145
Content-Type: application/json
```

**Request Body:**
```json
{
  "external_id": "VENTA-2026-000145",
  "i_tip_emi": 1,
  "i_ti_de": 1,
  "receptor_ruc": "4567890",
  "receptor_dv": "1",
  "receptor_nombre": "CLIENTE EJEMPLO S.R.L.",
  "receptor_dir": "Av. Mariscal López 1234",
  "receptor_num_cas": "1234",
  "c_dep_rec": 1,
  "d_des_dep_rec": "CAPITAL",
  "c_dis_rec": 1,
  "d_des_dis_rec": "ASUNCION (DISTRITO)",
  "c_ciu_rec": 1,
  "d_des_ciu_rec": "ASUNCION (DISTRITO)",
  "receptor_tel": "021-555-000",
  "d_cod_cliente": "CLI-001",
  "i_cond_ope": 1,
  "d_plazo_cre": "",
  "firmar": true,
  "enviar_sifen": true,
  "lineas": [
    {
      "d_cod_int": "SERV-001",
      "d_des_pro_ser": "Licencia anual de software",
      "d_cant_pro_ser": 1,
      "d_p_uni_pro_ser": 550000,
      "d_tasa_iva": 10,
      "c_uni_med": 77,
      "d_des_uni_med": "UNI"
    }
  ]
}
```

> **Certificado `.p12`:** Si el administrador ya cargó el certificado con su contraseña desde `POST /api/certificados`, Denarius la almacena cifrada y **no es necesario enviar `cert_password`** desde el sistema externo.

**Respuesta (`201 Created`):**
```json
{
  "id": 105,
  "empresa_id": 1,
  "cdc": "01800123456001001000004322026121111234567890",
  "numero_documento": 43,
  "d_fe_emi_de": "2026-12-11T14:50:00",
  "receptor_nombre": "CLIENTE EJEMPLO S.R.L.",
  "receptor_ruc": "4567890",
  "d_tot_gral_ope": 550000,
  "d_tot_iva": 50000,
  "estado_envio": "aprobado",
  "sifen_protocolo": "123456789012345",
  "cancelado": false,
  "external_id": "VENTA-2026-000145",
  "idempotency_key": "erp-venta-2026-000145",
  "created_at": "2026-12-11T14:50:01"
}
```

---

### 6.3 Otros Endpoints de Facturas, RUC, Clientes y Productos

| Método | Ruta | Scope | Descripción |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/facturas` | `facturas:read` | Lista facturas (`?skip=0&limit=100&estado=...&external_id=...&cdc=...`) |
| `GET` | `/api/v1/facturas/{id}` | `facturas:read` | Detalle completo (incluye `d_car_qr`, `xml_generado`, `xml_firmado`, `sifen_respuesta`) |
| `GET` | `/api/v1/facturas/by-cdc/{cdc}` | `facturas:read` | Buscar factura por CDC de 44 dígitos |
| `GET` | `/api/v1/facturas/by-external-id/{external_id}` | `facturas:read` | Buscar factura por ID del sistema externo |
| `GET` | `/api/v1/facturas/{id}/xml?firmado=true` | `facturas:read` | Descargar XML (`application/xml`) |
| `GET` | `/api/v1/facturas/{id}/kude` | `facturas:read` | Obtener representación gráfica KuDE (`text/html`) |
| `POST` | `/api/v1/facturas/{id}/firmar` | `facturas:write` | Firmar una factura en estado `pendiente` |
| `POST` | `/api/v1/facturas/{id}/enviar` | `facturas:write` | Enviar una factura `firmada` a SIFEN |
| `POST` | `/api/v1/facturas/{id}/cancelar` | `facturas:write` | Cancelar/invalidar factura (`{"motivo": "..."}`) |
| `POST` | `/api/v1/facturas/{id}/consultar-sifen` | `facturas:read` | Consultar estado actual del CDC en SIFEN |
| `GET` | `/api/v1/ruc/{ruc}` | `facturas:read` | Consultar datos de contribuyente en SIFEN por RUC |
| `GET` / `POST` | `/api/v1/clientes` | `clientes:read` / `write` | Listar o crear/actualizar (upsert) clientes por RUC |
| `GET` | `/api/v1/clientes/{ruc}` | `clientes:read` | Consultar cliente por RUC |
| `GET` / `POST` | `/api/v1/productos` | `productos:read` / `write` | Listar o crear productos por SKU |
| `GET` / `PATCH` | `/api/v1/productos/{sku\|id}` | `productos:read` / `write` | Consultar por SKU o actualizar producto/stock |

---

## 7. Webhooks (Denarius Connect)

Los webhooks permiten que Denarius notifique en tiempo real al sistema externo cuando cambia el estado de un Documento Electrónico.

### 7.1 Endpoints de gestión (`webhooks:manage`)
* `POST /api/v1/webhooks` — Registra un webhook (devuelve `secreto` generado automáticamente si no se envió).
* `GET /api/v1/webhooks` — Lista webhooks configurados.
* `PUT /api/v1/webhooks/{id}` — Actualiza URL, evento o estado `activo`.
* `DELETE /api/v1/webhooks/{id}` — Elimina el webhook.
* `POST /api/v1/webhooks/{id}/test` — Envía un evento `webhook.test` inmediato y retorna el resultado.
* `GET /api/v1/webhooks/{id}/deliveries` — Historial de entregas (`status_code`, `intentos`, `success`, `error`).

### 7.2 Eventos soportados
* `factura.creada`
* `factura.firmada`
* `factura.aprobada`
* `factura.rechazada`
* `factura.cancelada`
* `webhook.test`
* `*` (recibe todos los eventos)

### 7.3 Estructura del Webhook enviado por Denarius

**Headers enviados:**
```http
Content-Type: application/json
User-Agent: Denarius-Connect/1.0
X-Denarius-Event: factura.aprobada
X-Denarius-Delivery: 550e8400-e29b-41d4-a716-446655440000
X-Denarius-Timestamp: 1765475401
X-Denarius-Signature: sha256=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
```

**Body JSON:**
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "evento": "factura.aprobada",
  "empresa_id": 1,
  "timestamp": "2026-12-11T17:50:01.123456+00:00",
  "data": {
    "factura_id": 105,
    "cdc": "01800123456001001000004322026121111234567890",
    "numero_documento": 43,
    "external_id": "VENTA-2026-000145",
    "idempotency_key": "erp-venta-2026-000145",
    "estado_envio": "aprobado",
    "sifen_protocolo": "123456789012345",
    "d_tot_gral_ope": 550000,
    "d_tot_iva": 50000,
    "receptor_ruc": "4567890",
    "receptor_nombre": "CLIENTE EJEMPLO S.R.L.",
    "cancelado": false
  }
}
```

### 7.4 Verificación de firma HMAC-SHA256

La firma se calcula sobre `<X-Denarius-Timestamp>.<raw_body_bytes>` con el secreto del webhook.

**Ejemplo en Python:**
```python
import hashlib, hmac

def verificar_firma(raw_body: bytes, timestamp: str, signature_header: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)
```

**Ejemplo en Node.js:**
```javascript
const crypto = require("crypto");

function verificarFirma(rawBodyBuffer, timestamp, signatureHeader, secret) {
  const payload = Buffer.concat([Buffer.from(`${timestamp}.`, "utf8"), rawBodyBuffer]);
  const expected = "sha256=" + crypto.createHmac("sha256", secret).update(payload).digest("hex");
  return crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(signatureHeader));
}
```

### 7.5 Política de reintentos de Webhooks
* Su endpoint debe responder con código **`2xx`** en menos de **10 segundos**.
* Si responde `5xx`, `429` o ocurre un error de red, Denarius reintenta hasta **3 veces** con espera exponencial.
* Errores `4xx` (excepto `429`) no se reintentan automáticamente y quedan registrados en `/deliveries`.

---

## 8. Checklist de Puesta en Marcha para un Integrador

1. Configurar datos fiscales del emisor (`PUT /api/emisor`) y cargar el certificado `.p12` con su contraseña (`POST /api/certificados`).
2. Generar una API Key dedicada desde `POST /api/api-keys` con los scopes mínimos necesarios.
3. Validar conectividad con `GET /api/v1/status` y confirmar `certificado_activo: true` y `sifen_ambiente`.
4. Registrar el endpoint receptor de webhooks en `POST /api/v1/webhooks` y probarlo con `POST /api/v1/webhooks/{id}/test`.
5. Implementar el envío de `Idempotency-Key` y `external_id` en `POST /api/v1/facturas`.
6. Validar la firma `X-Denarius-Signature` en el receptor de webhooks antes de procesar eventos.
