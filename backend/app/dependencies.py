from __future__ import annotations

from collections.abc import Generator
import hmac

from fastapi import Header, HTTPException, Request, status
from sqlalchemy.orm import Session


def get_session(request: Request) -> Generator[Session, None, None]:
    yield from request.app.state.database.session()


def require_read(request: Request,
    x_sc_api_key: str | None = Header(default=None, alias="X-SC-API-Key"),
) -> None:
    settings = request.app.state.settings
    if not settings.public_reads:
        expected = settings.write_api_key
        if expected and isinstance(x_sc_api_key, str) and hmac.compare_digest(x_sc_api_key.encode(), expected.encode()):
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public reads are disabled.",
        )


def require_write(
    request: Request,
    x_sc_api_key: str | None = Header(default=None, alias="X-SC-API-Key"),
) -> None:
    settings = request.app.state.settings
    expected = settings.write_api_key

    if not expected:
        if settings.environment == "production":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Writes are disabled because no production write key is configured.",
            )
        return

    if x_sc_api_key != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid X-SC-API-Key header is required.",
        )


# SC-RESEARCH-SOURCES-01 (A02): research-source credentials. Constant-time comparison; an unset key fails closed in
# every environment (the generic write key's non-production waiver does not apply).
def _matches(presented: str | None, expected: str) -> bool:
    import hmac
    return bool(expected) and presented is not None and hmac.compare_digest(presented.encode(), expected.encode())


def require_research_service(
    request: Request,
    x_sc_service_key: str | None = Header(default=None, alias="X-SC-Service-Key"),
) -> None:
    expected = getattr(request.app.state.settings, "research_sources_service_key", "")
    if not expected:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Research-source service access is not configured.")
    if not _matches(x_sc_service_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="A valid X-SC-Service-Key header is required.")


def research_operator_status(request: Request) -> str:
    """'authorized', 'not-configured' or 'unauthorized' for the X-SC-Operator-Key header."""
    expected = getattr(request.app.state.settings, "research_sources_operator_key", "")
    if not expected:
        return "not-configured"
    return "authorized" if _matches(request.headers.get("X-SC-Operator-Key"), expected) else "unauthorized"


def require_research_operator(request: Request) -> None:
    state = research_operator_status(request)
    if state == "not-configured":
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Research-source operator access is not configured.")
    if state != "authorized":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="A valid X-SC-Operator-Key header is required.")
