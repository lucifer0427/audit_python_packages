"""輕量級記憶體速率限制中間件"""

import asyncio
import logging
import time
from collections import defaultdict

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

logger = logging.getLogger(__name__)


class InMemoryRateLimiter:
    """Sliding window rate limiter using in-memory storage."""

    def __init__(self, max_requests: int = 5, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = asyncio.Lock()
        self._requests: dict[str, list[float]] = defaultdict(list)

    async def is_allowed(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        async with self._lock:
            timestamps = self._requests[key]
            self._requests[key] = [t for t in timestamps if t > cutoff]
            if len(self._requests[key]) >= self.max_requests:
                return False
            self._requests[key].append(now)
            return True


class RateLimitMiddleware(BaseHTTPMiddleware):
    """FastAPI middleware for rate limiting POST /api/audit."""

    def __init__(self, app: ASGIApp, limiter: InMemoryRateLimiter, trust_proxy_headers: bool = False):
        super().__init__(app)
        self.limiter = limiter
        self.trust_proxy_headers = trust_proxy_headers

    def _get_client_ip(self, request: Request) -> str:
        if self.trust_proxy_headers:
            real_ip = request.headers.get("x-real-ip", "").strip()
            if real_ip:
                return real_ip
            forwarded_for = request.headers.get("x-forwarded-for", "").strip()
            if forwarded_for:
                return forwarded_for.split(",", 1)[0].strip()
        return request.client.host if request.client else "unknown"

    async def dispatch(self, request: Request, call_next):
        if (
            request.method == "POST"
            and request.url.path in ("/api/audit", "/api/audit/jobs")
            and self.limiter.max_requests > 0
        ):
            client_ip = self._get_client_ip(request)
            allowed = await self.limiter.is_allowed(client_ip)
            if not allowed:
                logger.warning("Rate limit exceeded for %s", client_ip)
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": (
                            f"請求過於頻繁，請稍後再試 "
                            f"(上限 {self.limiter.max_requests} 次/{self.limiter.window_seconds} 秒)"
                        )
                    },
                )
        return await call_next(request)
