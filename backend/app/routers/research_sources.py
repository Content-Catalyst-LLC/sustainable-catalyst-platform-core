"""SC-RESEARCH-SOURCES-01 read API: the framework contract, record conformance, and persisted legal/official
records (the local search the Library's unified discovery fans out to). 404 unless SC_CORE_RESEARCH_SOURCES_ENABLED.
Live provider calls happen only through the existing write-authenticated ingest route, under each connector's
request budget. Responses are never indexable."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..dependencies import get_session, require_read
from ..models import LiveDataObservation
from ..services.research_sources import RecordClass, conformance_report, framework_document

router = APIRouter(prefix="/v1/research-sources", tags=["research-sources"])
HEADERS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "private, max-age=60"}


def _enabled(request: Request) -> None:
    if not getattr(request.app.state.settings, "research_sources_enabled", False):
        raise HTTPException(status_code=404, detail="Not found")


@router.get("/framework", dependencies=[Depends(_enabled), Depends(require_read)])
def framework(request: Request):
    return JSONResponse(framework_document(True), headers=HEADERS)


@router.post("/conformance", dependencies=[Depends(_enabled), Depends(require_read)])
def conformance(payload: dict[str, Any]):
    records = payload.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 500:
        raise HTTPException(status_code=422, detail="records must be a list of 1 to 500 items")
    return JSONResponse(conformance_report(records), headers=HEADERS)


@router.get("/records", dependencies=[Depends(_enabled), Depends(require_read)])
def records(
    q: str = Query(default="", max_length=300),
    record_class: RecordClass | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    db: Session = Depends(get_session),
):
    """Persisted records only (no provider call). Text match on title; newest first."""
    stmt = select(LiveDataObservation).where(LiveDataObservation.domain == "legal_us", LiveDataObservation.public.is_(True))
    terms = [t for t in q.split() if len(t) >= 2][:8]
    if terms:
        stmt = stmt.where(*[LiveDataObservation.value_text.ilike(f"%{t.replace('%', '').replace('_', '')}%") for t in terms])
    rows = db.scalars(stmt.order_by(LiveDataObservation.observed_at.desc()).limit(500)).all()
    items = []
    for row in rows:
        record = (row.metadata_json or {}).get("research_source_record")
        if not isinstance(record, dict):
            continue
        if record_class and record.get("record_class") != record_class.value:
            continue
        items.append(record)
    page = items[offset:offset + limit]
    return JSONResponse({"contract": "sc.core.research-source-record.v1", "query": q, "total": len(items),
                         "limit": limit, "offset": offset, "items": page, "provider_called": False}, headers=HEADERS)


@router.get("/records/{record_id}", dependencies=[Depends(_enabled), Depends(require_read)])
def record(record_id: str, db: Session = Depends(get_session)):
    """One persisted record by its deterministic id (the Library proxies this for Citation Studio imports)."""
    if not record_id.startswith("rsr:") or len(record_id) != 44:
        raise HTTPException(status_code=404, detail="Not found")
    row = db.scalars(select(LiveDataObservation).where(
        LiveDataObservation.domain == "legal_us", LiveDataObservation.public.is_(True),
        LiveDataObservation.source_record_id == record_id).order_by(LiveDataObservation.retrieved_at.desc()).limit(1)).first()
    item = (row.metadata_json or {}).get("research_source_record") if row else None
    if not isinstance(item, dict):
        raise HTTPException(status_code=404, detail="Not found")
    return JSONResponse({"contract": "sc.core.research-source-record.v1", "item": item, "provider_called": False}, headers=HEADERS)
