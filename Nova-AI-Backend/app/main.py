"""Nova AI backend application entrypoint."""
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api import auth, chat, users
from app.config import settings
from app.core.access_log import AccessLogMiddleware
from app.core.body_limit import BodyLimitMiddleware
from app.core.exceptions import register_exception_handlers
from app.core.logging import get_logger, setup_logging
from app.db.session import engine
from app.services.token_usage_retention_service import run_token_usage_retention_loop
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        # HSTS - force HTTPS (1 year, include subdomains, preload)
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains; preload"
        )

        # CSP - You can test in Report-Only mode first
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "  # needed if inline CSS exists
            "img-src 'self' data: https:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "  # Clickjacking protection
            "base-uri 'self'; "
            "form-action 'self';"
        )

        # Clickjacking protection (double protection with CSP frame-ancestors)
        response.headers["X-Frame-Options"] = "DENY"

        # MIME sniffing protection
        response.headers["X-Content-Type-Options"] = "nosniff"

        # Restrict browser features
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), "
            "payment=(), usb=(), magnetometer=(), "
            "gyroscope=(), fullscreen=(self)"
        )

        # Extra: limit referrer information
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        return response


setup_logging()
logger = get_logger(__name__)


def check_mail_config(dev_console: bool, brevo_api_key: str) -> None:
    # Fail closed: only an explicit ENVIRONMENT=development (see Settings.dev_mail_console) may skip the key.
    if not dev_console and not brevo_api_key:
        raise RuntimeError("BREVO_API_KEY is required unless ENVIRONMENT=development is set explicitly")


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_mail_config(settings.dev_mail_console, settings.brevo_api_key)
    logger.info("Nova AI backend starting up (environment=%s)", settings.environment)
    retention_task = asyncio.create_task(run_token_usage_retention_loop())
    yield
    logger.info("Nova AI backend shutting down")
    retention_task.cancel()
    try:
        await retention_task
    except asyncio.CancelledError:
        pass
    await engine.dispose()


def docs_urls(s) -> dict:
    # Docs only on an explicit ENVIRONMENT=development; unset or any other value fails closed.
    on = s.is_development
    return {
        "docs_url": "/docs" if on else None,
        "redoc_url": "/redoc" if on else None,
        "openapi_url": "/openapi.json" if on else None,
    }


app = FastAPI(
    title="Nova AI",
    description="Production backend for the Nova AI chat assistant.",
    version="1.0.0",
    lifespan=lifespan,
    servers=[{"url": settings.backend_url, "description": settings.environment}],
    **docs_urls(settings),
)

# Innermost, so its 413 still gets security and CORS headers.
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Added last = outermost, so it also logs requests CORS answers (preflight) and the final status.
app.add_middleware(AccessLogMiddleware)

register_exception_handlers(app)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(chat.router)


@app.get("/health", tags=["health"])
async def health_check() -> dict:
    """Basic liveness endpoint."""
    return {"success": True, "message": "Nova AI backend is running", "error": None}
