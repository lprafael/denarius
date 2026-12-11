from __future__ import annotations

import hashlib
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Middleware de rate limiting con ventana deslizante de 60 segundos.
    Aplica límites por API Key (si está presente) o por IP de origen.
    """

    def __init__(self, app, max_requests_per_minute: int | None = None):
        super().__init__(app)
        self.max_requests = max_requests_per_minute
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def _get_limit(self) -> int:
        if self.max_requests is not None:
            return self.max_requests
        return settings.rate_limit_per_minute

    def _client_key(self, request: Request) -> str:
        api_key = request.headers.get("x-api-key")
        if api_key:
            digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
            return f"key:{digest}"
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer dnk_"):
            token = auth.split(" ", 1)[1].strip()
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
            return f"key:{digest}"
        host = request.client.host if request.client else "unknown"
        return f"ip:{host}"

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    async def dispatch(self, request: Request, call_next):
        # Excluir healthcheck y docs
        path = request.url.path
        if path in ("/api/health", "/docs", "/redoc", "/openapi.json"):
            return await call_next(request)

        limit = self._get_limit()
        if limit <= 0:
            return await call_next(request)

        now = time.time()
        window_start = now - 60.0
        bucket_key = self._client_key(request)

        with self._lock:
            bucket = self._buckets[bucket_key]
            while bucket and bucket[0] <= window_start:
                bucket.popleft()

            if len(bucket) >= limit:
                reset_at = int(bucket[0] + 60)
                retry_after = max(1, int(bucket[0] + 60 - now))
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": "Límite de solicitudes excedido. Intente nuevamente más tarde.",
                        "retry_after_seconds": retry_after,
                    },
                    headers={
                        "X-RateLimit-Limit": str(limit),
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": str(reset_at),
                        "Retry-After": str(retry_after),
                    },
                )

            bucket.append(now)
            remaining = max(0, limit - len(bucket))
            reset_at = int(bucket[0] + 60)

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(reset_at)
        return response
