from __future__ import annotations

import uuid
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings


SENSITIVE_PATH_PREFIXES = (
    "/api/auth",
    "/api/api-keys",
    "/api/certificados",
    "/api/v1/webhooks",
)


class SecurityHardeningMiddleware(BaseHTTPMiddleware):
    """
    Aplica cabeceras de seguridad HTTP estándar (OWASP), trazabilidad por X-Request-ID,
    control de caché en endpoints sensibles y límite máximo de tamaño de cuerpo HTTP.
    """

    async def dispatch(self, request: Request, call_next):
        # 1. Validar tamaño máximo de payload (protección contra DoS por memoria)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > settings.max_request_body_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": f"Payload demasiado grande. Máximo permitido: {settings.max_request_body_bytes} bytes."
                        },
                    )
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "Header Content-Length inválido"})

        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        response = await call_next(request)

        # 2. Cabeceras de seguridad OWASP
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["X-XSS-Protection"] = "0"

        if settings.sifen_ambiente == "prod":
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"

        # 3. Evitar cacheo de respuestas con credenciales o secretos
        if request.url.path.startswith(SENSITIVE_PATH_PREFIXES):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response.headers["Pragma"] = "no-cache"

        return response
