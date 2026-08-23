import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.chats import router as chats_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.search import router as search_router
from app.api.traces import router as traces_router
from app.config import settings
from app.core.logging import configure_logging, get_logger, request_id_var, trace_id_var, user_id_var
from app.db.session import dispose_engine

configure_logging()
log = get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info(
        "starting",
        extra={
            "env": settings.app_env,
            "version": settings.app_version,
            "generation": settings.generation_configured,
            "embeddings": settings.embeddings_configured,
            "model": settings.openai_model,
        },
    )
    if not settings.generation_configured:
        log.warning("OPENAI_API_KEY is not set — running in offline answer mode")
    if not settings.embeddings_configured:
        log.warning(
            "DASHSCOPE_API_KEY is not set — using deterministic offline embeddings. "
            "Vectors are tagged 'offline-hash-v1' and are not comparable to provider vectors."
        )
    yield
    # Returns pooled connections instead of leaving Cloud SQL to time them out.
    dispose_engine()
    log.info("stopped")


app = FastAPI(
    title="Luna Agentic RAG",
    version=settings.app_version,
    lifespan=lifespan,
    # Interactive docs leak the full schema; keep them off in production.
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None,
    openapi_url=None if settings.is_production else "/openapi.json",
)

if settings.is_production:
    # Blocks Host-header spoofing; Cloud Run terminates TLS in front of us.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*.run.app", "*.a.run.app"])

app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
    expose_headers=[REQUEST_ID_HEADER],
    max_age=600,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Attach a request id, time the request, and log the outcome once."""
    incoming = request.headers.get(REQUEST_ID_HEADER, "")
    request_id = incoming if 0 < len(incoming) <= 64 else uuid.uuid4().hex
    request_id_var.set(request_id)
    user_id_var.set("")

    # Cloud Run injects this; recording it correlates our logs with the request
    # entry Google writes.
    if cloud_trace := request.headers.get("x-cloud-trace-context", ""):
        trace_id = cloud_trace.split("/")[0]
        if settings.gcp_project and trace_id:
            trace_id_var.set(f"projects/{settings.gcp_project}/traces/{trace_id}")

    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception(
            "unhandled error",
            extra={
                "method": request.method,
                "path": request.url.path,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )
        raise

    duration_ms = int((time.perf_counter() - started) * 1000)
    response.headers[REQUEST_ID_HEADER] = request_id
    # Health checks fire constantly and would drown the logs.
    if request.url.path not in {"/health", "/ready"}:
        log.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
            },
        )
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if settings.is_production:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    """Flatten pydantic errors into a single readable message.

    The default payload nests error objects the frontend then has to reassemble;
    this returns something a UI can show directly.
    """
    messages = []
    for error in exc.errors():
        location = ".".join(str(p) for p in error.get("loc", ()) if p not in {"body", "query"})
        messages.append(f"{location}: {error.get('msg')}" if location else str(error.get("msg")))
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "; ".join(messages) or "invalid request"},
    )


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """Never leak a stack trace or internal message to a client."""
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": "internal server error",
            "request_id": request_id_var.get(),
        },
    )


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(chats_router)
app.include_router(chat_router)
app.include_router(documents_router)
app.include_router(search_router)
app.include_router(traces_router)
