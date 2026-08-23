from fastapi import APIRouter, HTTPException, Response, status

from app.config import settings
from app.core.logging import get_logger
from app.db.session import check_database

log = get_logger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict:
    """Liveness. Must stay dependency-free: a dependency check here would make
    Cloud Run restart a healthy container whenever the database blips."""
    return {"ok": True, "service": settings.app_name, "version": settings.app_version}


@router.get("/ready")
def ready(response: Response) -> dict:
    """Readiness. Fails the instance out of the load balancer when the database
    is unreachable, without killing the container."""
    try:
        check_database()
    except Exception as exc:
        log.error("readiness check failed", extra={"error": str(exc)[:300]})
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "database is not reachable"
        ) from exc
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "database": True}


@router.get("/api/config")
def public_config() -> dict:
    """Capabilities the UI needs to render honestly.

    Deliberately exposes only booleans — never model names, endpoints or keys —
    so an unauthenticated caller learns nothing exploitable, while the UI can
    show a truthful "running in offline mode" banner.
    """
    return {
        "app_name": settings.app_name,
        "version": settings.app_version,
        "registration_open": settings.allow_registration,
        "generation_enabled": settings.generation_configured,
        "embeddings_enabled": settings.embeddings_configured,
        "web_search_enabled": True,
        "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
        "max_message_chars": settings.max_message_chars,
    }
