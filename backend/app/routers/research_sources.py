"""SC-RESEARCH-SOURCES-01 read API: the framework contract, record conformance, and persisted legal/official
records (the local search the Library's unified discovery fans out to). 404 unless SC_CORE_RESEARCH_SOURCES_ENABLED.

A02 (Codex Phase A): these are SERVICE routes. They need X-SC-Service-Key (SC_CORE_RESEARCH_SOURCES_SERVICE_KEY) and do
not depend on the global public-reads switch; with no key configured they fail closed (503). Every stored record is
re-validated at this read boundary (A04) and passes the rights-aware serving decision (A02/A05): provider terms
verified, provider flag on now, redistribution allowed. Withheld records are counted, never returned or repaired.
Live provider calls happen only through the operator-authorized ingest route. Responses are never indexable."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..dependencies import get_session, require_research_service
from ..models import LiveDataObservation
from ..services.research_sources import (
    RECORD_CONTRACT_REVISION,
    RecordClass,
    conformance_report,
    framework_document,
    serving_decision,
)

router = APIRouter(prefix="/v1/research-sources", tags=["research-sources"])
HEADERS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "private, no-store"}


def _enabled(request: Request) -> None:
    if not getattr(request.app.state.settings, "research_sources_enabled", False):
        raise HTTPException(status_code=404, detail="Not found", headers=HEADERS)


GATES = [Depends(_enabled), Depends(require_research_service)]


@router.get("/framework", dependencies=GATES)
def framework(request: Request):
    return JSONResponse({**framework_document(True), "record_contract_revision": RECORD_CONTRACT_REVISION}, headers=HEADERS)


@router.post("/conformance", dependencies=GATES)
def conformance(payload: dict[str, Any]):
    records = payload.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 500:
        raise HTTPException(status_code=422, detail="records must be a list of 1 to 500 items")
    return JSONResponse(conformance_report(records), headers=HEADERS)


def _research_rows(db: Session):
    # Research-source observations are persisted non-public (A02); they are reachable only through these routes.
    return select(LiveDataObservation).where(LiveDataObservation.domain == "legal_us")


@router.get("/records", dependencies=GATES)
def records(
    request: Request,
    q: str = Query(default="", max_length=300),
    record_class: RecordClass | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    db: Session = Depends(get_session),
):
    """Persisted records only (no provider call). Text match on title; newest first."""
    stmt = _research_rows(db)
    terms = [t for t in q.split() if len(t) >= 2][:8]
    if terms:
        stmt = stmt.where(*[LiveDataObservation.value_text.ilike(f"%{t.replace('%', '').replace('_', '')}%") for t in terms])
    rows = db.scalars(stmt.order_by(LiveDataObservation.observed_at.desc()).limit(500)).all()
    settings = request.app.state.settings
    items, withheld = [], {}
    for row in rows:
        record, reason = serving_decision((row.metadata_json or {}).get("research_source_record"), settings)
        if record is None:
            withheld[reason] = withheld.get(reason, 0) + 1
            continue
        if record_class and record.get("record_class") != record_class.value:
            continue
        items.append(record)
    page = items[offset:offset + limit]
    return JSONResponse({"contract": "sc.core.research-source-record.v1", "contract_revision": RECORD_CONTRACT_REVISION,
                         "query": q, "total": len(items), "limit": limit, "offset": offset, "items": page,
                         "withheld": withheld, "provider_called": False}, headers=HEADERS)


@router.get("/records/{record_id}", dependencies=GATES)
def record(record_id: str, request: Request, db: Session = Depends(get_session)):
    """One persisted record by its deterministic id (the Library proxies this for Citation Studio imports)."""
    if not record_id.startswith("rsr:") or len(record_id) != 44:
        raise HTTPException(status_code=404, detail="Not found", headers=HEADERS)
    row = db.scalars(_research_rows(db).where(LiveDataObservation.source_record_id == record_id)
                     .order_by(LiveDataObservation.retrieved_at.desc()).limit(1)).first()
    item, _reason = serving_decision((row.metadata_json or {}).get("research_source_record") if row else None,
                                     request.app.state.settings)
    if item is None or item.get("record_id") != record_id:
        raise HTTPException(status_code=404, detail="Not found", headers=HEADERS)
    return JSONResponse({"contract": "sc.core.research-source-record.v1", "contract_revision": RECORD_CONTRACT_REVISION,
                         "item": item, "provider_called": False}, headers=HEADERS)
