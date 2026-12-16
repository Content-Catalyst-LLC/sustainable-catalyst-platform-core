from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import threading
from typing import Any
import xml.etree.ElementTree as ET

import httpx
from fastapi import HTTPException
from sqlalchemy import and_, desc, func, select, text
from sqlalchemy.orm import Session

from ..connectors import ADAPTERS, NormalizedObservation
from ..connectors.us_legal import (
    CREDENTIAL_SETTINGS as RESEARCH_CREDENTIAL_SETTINGS,
    RESEARCH_SOURCE_ADAPTERS,
    assert_bound_endpoint,
    candidate_citation_count,
)
from .data_fabric import materialize_observation, materialize_scientific_record
from .scientific_service_fabric import materialize_record_binding
from .humanitarian import materialize_live_observation
from .reliability import emit_event, evaluate_alerts
from ..models import (
    LiveDataConnector,
    LiveDataIngestionRun,
    LiveDataObservation,
    LiveDataRawRecord,
    LiveDataSource,
    InternationalLawRecord,
    ScientificDataRecord,
    EconomicDataRecord,
)

APPROVED_SOURCE_STATUSES = {
    "APPROVED_FREE",
    "APPROVED_WITH_ATTRIBUTION",
    "APPROVED_METADATA_ONLY",
    "APPROVED_SELF_HOSTED",
}


SENSITIVE_PARAMETER_PARTS = ("api_key", "apikey", "user_id", "userid", "token", "secret", "password", "authorization", "credential", "registrationkey")

def redact_parameters(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if any(part in normalized for part in SENSITIVE_PARAMETER_PARTS):
                result[key] = "[redacted]"
            else:
                result[key] = redact_parameters(item)
        return result
    if isinstance(value, list):
        return [redact_parameters(item) for item in value]
    return value


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def international_law_record_id(connector_id: str, source_record_id: str, record_type: str) -> str:
    return hashlib.sha256(f"{connector_id}|{source_record_id}|{record_type}".encode("utf-8")).hexdigest()


def scientific_data_record_id(connector_id: str, source_record_id: str, record_type: str) -> str:
    return hashlib.sha256(f"science|{connector_id}|{source_record_id}|{record_type}".encode("utf-8")).hexdigest()


def economic_data_record_id(connector_id: str, source_record_id: str, record_type: str) -> str:
    return hashlib.sha256(f"economics|{connector_id}|{source_record_id}|{record_type}".encode("utf-8")).hexdigest()


def observation_id(connector_id: str, observation: NormalizedObservation) -> str:
    basis = "|".join(
        [
            connector_id,
            observation.source_record_id,
            observation.metric,
            ensure_utc(observation.observed_at).isoformat(),
        ]
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def classify_freshness(
    requested_status: str | None,
    *,
    observed_at: datetime,
    retrieved_at: datetime,
    freshness_window_seconds: int,
) -> str:
    if requested_status:
        return requested_status
    observed = ensure_utc(observed_at)
    retrieved = ensure_utc(retrieved_at)
    if observed > retrieved:
        return "forecast"
    age = max(0.0, (retrieved - observed).total_seconds())
    if age <= min(freshness_window_seconds, 3600):
        return "near_real_time"
    if age <= freshness_window_seconds:
        return "current"
    return "stale"


_BUDGET_LOCKS: dict[str, threading.Lock] = {}
_BUDGET_LOCKS_GUARD = threading.Lock()

# A03 (Codex Phase A): mandatory per-account caps live in code, keyed by adapter, and cannot be raised or regrouped by
# editing a connector's configuration (a configured request_budget can only tighten them). CourtListener: default
# authenticated limits 5/min, 50/h, 125/day per account (REST v4 docs as read 2026-12-13) plus the citation-lookup
# content throttle; the citation figures are conservative until the authorized Phase B smoke confirms them.
MANDATORY_BUDGETS: dict[str, dict[str, Any]] = {
    "courtlistener_search_v4": {"group": "courtlistener-account", "per_minute": 5, "per_hour": 50, "per_day": 125},
    "courtlistener_citation_lookup_v4": {"group": "courtlistener-account", "per_minute": 5, "per_hour": 50, "per_day": 125,
                                         "citations_per_minute": 60, "citations_per_request": 60},
    "govinfo_search_v1": {"group": "govinfo-key", "per_hour": 1000, "per_day": 10000},
}
_WINDOWS = (("per_minute", 60), ("per_hour", 3600), ("per_day", 86400))
UPSTREAM_DEFAULT_COOLDOWN_SECONDS = 60
UPSTREAM_MAX_COOLDOWN_SECONDS = 86400
RESEARCH_FREEFORM_PARAMETERS = ("text", "query", "q")


def effective_budget(connector: LiveDataConnector) -> dict[str, Any]:
    """The budget that is enforced: the mandatory cap for the adapter, tightened (never loosened) by configuration."""
    configured = (connector.configuration_json or {}).get("request_budget") or {}
    mandatory = MANDATORY_BUDGETS.get(connector.adapter)
    if not mandatory:
        if not configured:
            return {}
        return {**{k: v for k, v in configured.items() if k != "shared_budget_group"},
                "group": str(configured.get("shared_budget_group") or connector.id)}
    out = dict(mandatory)
    for key, value in configured.items():
        if key in out and key != "group" and isinstance(value, int) and not isinstance(value, bool) and 0 < value < out[key]:
            out[key] = value
    return out


class _ResearchQueryLogRedactor(logging.Filter):
    """A02: httpx logs every request URL at INFO. For research-source hosts the query string carries freeform search
    terms, so it is replaced before any handler sees the record. (Credentials are never in URLs: they are headers.)"""
    HOSTS = frozenset({"www.courtlistener.com", "api.govinfo.gov"})

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and any(isinstance(a, httpx.URL) and a.host in self.HOSTS for a in args):
            record.args = tuple(
                (str(a.copy_with(query=None)) + ("?[redacted]" if a.query else "")) if isinstance(a, httpx.URL) and a.host in self.HOSTS else a
                for a in args)
        return True


logging.getLogger("httpx").addFilter(_ResearchQueryLogRedactor())


def research_stored_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    """A02: freeform lookup input (citation text, search terms) is not retained; only its digest and length are."""
    out: dict[str, Any] = {}
    for key, value in redact_parameters(dict(parameters)).items():
        if str(key).lower() in RESEARCH_FREEFORM_PARAMETERS and isinstance(value, str):
            out[key] = {"sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(), "length": len(value), "retained": False}
        else:
            out[key] = value
    return out


def scrub_secrets(value: Any, secrets: list[str]) -> Any:
    """Replace any configured credential that a provider echoes back before anything is stored."""
    secrets = [x for x in secrets if x and len(x) >= 4]
    if not secrets:
        return value
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {scrub_secrets(k, secrets): scrub_secrets(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_secrets(v, secrets) for v in value]
    return value


def _retry_after_seconds(header: str | None, now: datetime) -> int:
    """Retry-After as delta-seconds or HTTP-date; a default cooldown when absent or unparseable; capped at one day."""
    raw = (header or "").strip()
    seconds = UPSTREAM_DEFAULT_COOLDOWN_SECONDS
    if raw.isdigit():
        seconds = int(raw)
    elif raw:
        try:
            from email.utils import parsedate_to_datetime
            seconds = int((ensure_utc(parsedate_to_datetime(raw)) - now).total_seconds())
        except (TypeError, ValueError, IndexError):
            seconds = UPSTREAM_DEFAULT_COOLDOWN_SECONDS
    return max(1, min(seconds, UPSTREAM_MAX_COOLDOWN_SECONDS))


_HOP_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


async def _bounded_research_request(client: httpx.AsyncClient, request, params: dict, max_bytes: int) -> httpx.Response:
    """A08: research adapters stream the body and stop at the byte cap, instead of buffering it and checking after.
    A declared Content-Length over the cap is refused before any body is read."""
    async with client.stream(request.method, request.url, params=params, headers=request.headers,
                             json=request.json_body, data=request.data) as streamed:
        declared = streamed.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise LiveDataRuntimeError(f"Upstream response exceeded the {max_bytes}-byte connector limit.", 502)
        chunks, size = [], 0
        async for chunk in streamed.aiter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise LiveDataRuntimeError(f"Upstream response exceeded the {max_bytes}-byte connector limit.", 502)
            chunks.append(chunk)
        headers = [(k, v) for k, v in streamed.headers.multi_items() if k.lower() not in _HOP_HEADERS]
        return httpx.Response(streamed.status_code, headers=headers, content=b"".join(chunks), request=streamed.request)


@contextmanager
def _budget_lock(db: Session, connector: LiveDataConnector):
    """Serialize budget check + run insert per budget group: a process lock everywhere, plus a transaction-scoped
    PostgreSQL advisory lock (released by the commit) so several workers/processes also serialize."""
    budget = effective_budget(connector)
    if not budget:
        yield
        return
    group = str(budget["group"])
    with _BUDGET_LOCKS_GUARD:
        lock = _BUDGET_LOCKS.setdefault(group, threading.Lock())
    with lock:
        if db.get_bind().dialect.name == "postgresql":
            key = int.from_bytes(hashlib.sha256(f"sc-live-budget:{group}".encode()).digest()[:8], "big", signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
        try:
            yield
        except BaseException:
            db.rollback()
            raise


class LiveDataRuntimeError(RuntimeError):
    def __init__(self, detail: str, status_code: int = 400, *, retry_after: int | None = None):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after  # A08: seconds, for 429 responses (throttled, budget reached)


class LiveDataRuntime:
    def __init__(self, settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def _source_gate(self, source: LiveDataSource) -> None:
        if not source.active:
            raise LiveDataRuntimeError("The source is inactive.", 503)
        if self.settings.live_data_strict_free_sources:
            if source.access_cost != "free" or source.credit_card_required:
                raise LiveDataRuntimeError(
                    "The source does not pass the strict free-source acceptance gate.", 403
                )
            if source.review_status not in APPROVED_SOURCE_STATUSES:
                raise LiveDataRuntimeError(
                    "The source license or automated-access review is incomplete.", 403
                )

    def _connector_or_error(
        self, db: Session, connector_id: str
    ) -> tuple[LiveDataConnector, LiveDataSource]:
        connector = db.get(LiveDataConnector, connector_id)
        if connector is None:
            raise LiveDataRuntimeError("Unknown live-data connector.", 404)
        source = db.get(LiveDataSource, connector.source_id)
        if source is None:
            raise LiveDataRuntimeError("The connector source record is missing.", 500)
        if not self.settings.live_data_enabled:
            raise LiveDataRuntimeError("Live-data integration is disabled.", 503)
        if not connector.enabled or connector.status != "active":
            raise LiveDataRuntimeError("The connector is disabled.", 503)
        self._source_gate(source)
        return connector, source

    def connector_configuration_status(self, connector: LiveDataConnector) -> str:
        if connector.adapter not in ADAPTERS:
            return "adapter_missing"
        provider_flag = {"courtlistener_search_v4": "research_sources_courtlistener",
                         "courtlistener_citation_lookup_v4": "research_sources_courtlistener",
                         "govinfo_search_v1": "research_sources_govinfo"}.get(connector.adapter)
        if provider_flag and not (getattr(self.settings, "research_sources_enabled", False)
                                  and getattr(self.settings, provider_flag, False)):
            return "subsystem_disabled"  # SC-RESEARCH-SOURCES-01: framework flag AND the provider's own flag
        if connector.adapter in RESEARCH_CREDENTIAL_SETTINGS and not getattr(self.settings, RESEARCH_CREDENTIAL_SETTINGS[connector.adapter], ""):
            return "credential_required"
        if connector.id == "fred.series-observations" and not self.settings.fred_api_key:
            return "credential_required"
        if connector.id == "ocha.hdx-hapi":
            hdx_identifier = self.settings.hdx_hapi_app_identifier.strip()
            if (
                not hdx_identifier
                or hdx_identifier == "sustainable-catalyst-platform-core"
            ):
                return "registration_required"
        if connector.id == "ocha.reliefweb-reports" and not self.settings.reliefweb_appname:
            return "registration_required"
        if connector.id == "ohchr.uhri-recommendations" and not self.settings.uhri_api_url:
            return "endpoint_registration_required"
        if connector.id == "materials-project.summary" and not self.settings.materials_project_api_key:
            return "credential_required"
        if connector.id == "imf.sdmx" and not self.settings.imf_api_base_url:
            return "endpoint_registration_required"
        if connector.id == "bea.statistics" and not self.settings.bea_api_key:
            return "credential_required"
        if connector.id == "eia.v2-data" and not self.settings.eia_api_key:
            return "credential_required"
        if not self.settings.live_data_enabled:
            return "subsystem_disabled"
        if not connector.enabled:
            return "disabled"
        return "configured"

    def _enforce_request_budget(self, db: Session, connector: LiveDataConnector, *, citations: int = 0,
                                now: datetime | None = None) -> None:
        """SC-RESEARCH-SOURCES-01: per-minute/hour/day dispatch budgets, counted from persisted runs so they hold across
        processes and restarts. Connectors in one budget group share one budget (one provider account).

        A03: only runs that reached the dispatch step count (``status != 'rejected'``: requests refused before
        dispatch are tracked separately and never consume budget); windows are inclusive (a run exactly 60 s old still
        counts toward the minute); a provider throttle (HTTP 429 / per-citation 429) stops dispatch for the group
        until its Retry-After passes; the citation-lookup content limit counts submitted citations per minute."""
        budget = effective_budget(connector)
        if not budget:
            return
        group = budget["group"]
        ids = [row.id for row in db.scalars(select(LiveDataConnector)).all()
               if row.id == connector.id or effective_budget(row).get("group") == group]
        now = now or utcnow()
        counted = and_(LiveDataIngestionRun.connector_id.in_(ids), LiveDataIngestionRun.status != "rejected")
        for run in db.scalars(select(LiveDataIngestionRun).where(
                counted, LiveDataIngestionRun.started_at >= now - timedelta(seconds=UPSTREAM_MAX_COOLDOWN_SECONDS))).all():
            until = (run.details_json or {}).get("throttled_until")
            if until:
                try:
                    until_at = ensure_utc(datetime.fromisoformat(str(until)))
                except ValueError:
                    continue
                if until_at > now:
                    raise LiveDataRuntimeError(
                        f"Provider is throttling this account; retry after {until_at.isoformat()}.", 429,
                        retry_after=max(1, int((until_at - now).total_seconds())))
        for key, seconds in _WINDOWS:
            limit = budget.get(key)
            if not limit:
                continue
            since = now - timedelta(seconds=seconds)
            used = db.scalar(select(func.count()).select_from(LiveDataIngestionRun).where(
                counted, LiveDataIngestionRun.started_at >= since)) or 0
            if used >= int(limit):
                raise LiveDataRuntimeError(
                    f"Provider request budget reached ({key.replace('_', ' ')}: {limit}). Try again later.", 429,
                    retry_after=seconds)
        cap = budget.get("citations_per_minute")
        if cap and citations:
            recent = db.scalars(select(LiveDataIngestionRun).where(
                counted, LiveDataIngestionRun.started_at >= now - timedelta(seconds=60))).all()
            used = sum(int((r.details_json or {}).get("citations_submitted") or 0) for r in recent)
            if used + citations > int(cap):
                raise LiveDataRuntimeError(
                    f"Citation lookup budget reached (citations per minute: {cap}). Try again later.", 429, retry_after=60)

    async def ingest(
        self,
        db: Session,
        connector_id: str,
        *,
        parameters: dict[str, Any] | None = None,
        requested_by: str = "platform-core",
        run_type: str = "manual",
        operator_authorized: bool = False,
    ) -> LiveDataIngestionRun:
        if not self.settings.live_data_ingest_enabled:
            raise LiveDataRuntimeError("Live-data ingestion is disabled.", 503)
        connector, source = self._connector_or_error(db, connector_id)
        adapter = ADAPTERS.get(connector.adapter)
        if adapter is None:
            raise LiveDataRuntimeError("The connector adapter is unavailable.", 503)
        if self.connector_configuration_status(connector) != "configured":
            raise LiveDataRuntimeError(
                f"Connector configuration incomplete: {self.connector_configuration_status(connector)}.",
                503,
            )

        research = connector.adapter in RESEARCH_SOURCE_ADAPTERS
        if research and not operator_authorized:
            # A02: credentialed research-source calls need an authenticated operator (the HTTP route checks
            # X-SC-Operator-Key). Workers, schedulers and failover paths never dispatch them.
            raise LiveDataRuntimeError("Research-source ingestion requires operator authorization.", 403)
        request_parameters = dict(parameters or {})
        stored_parameters = research_stored_parameters(request_parameters) if research else redact_parameters(request_parameters)
        secrets = [str(getattr(self.settings, RESEARCH_CREDENTIAL_SETTINGS[connector.adapter], "") or "")] if research else []
        run = LiveDataIngestionRun(
            connector_id=connector.id,
            run_type=run_type,
            requested_by=requested_by,
            parameters_json=stored_parameters,
            status="running",
        )
        prepared = None
        citations = 0
        if research:
            # A03: validation happens BEFORE the budget step. A refused request is recorded as 'rejected' with
            # dispatch_attempted=False and never consumes the provider budget.
            try:
                prepared = adapter.build_request(connector, request_parameters, self.settings)
                budget = effective_budget(connector)
                if budget.get("citations_per_request"):
                    citations = max(1, candidate_citation_count(str(request_parameters.get("text") or "")))
                    if citations > int(budget["citations_per_request"]):
                        raise ValueError(f"Citation lookup is limited to {budget['citations_per_request']} citations per request")
            except (ValueError, TypeError) as exc:
                run.status = "rejected"
                run.error_message = f"Refused before dispatch: {exc}"[:2000]
                run.details_json = {"dispatch_attempted": False, "pre_dispatch_rejected": True}
                run.started_at = run.completed_at = utcnow()
                db.add(run)
                db.commit()
                raise LiveDataRuntimeError(f"Request refused before dispatch: {exc}", 422) from exc
            run.details_json = {"dispatch_attempted": True, "citations_submitted": citations}
        # SC-RESEARCH-SOURCES-01: check the budget and record the run as one serialized step, so concurrent
        # requests cannot all pass the check before any of them is counted (Codex Phase A finding).
        with _budget_lock(db, connector):
            now = utcnow()
            self._enforce_request_budget(db, connector, citations=citations, now=now)
            run.started_at = now
            db.add(run)
            db.commit()
        db.refresh(run)

        dispatched: list[str] = []

        async def _bound_dispatch(outgoing: httpx.Request) -> None:
            # A01: every request the client actually sends is re-checked against the adapter's exact endpoint, so
            # no redirect, retry or rewritten URL can reach any other host, port, path or method.
            assert_bound_endpoint(connector.adapter, outgoing.method, str(outgoing.url))
            dispatched.append(f"{outgoing.method} {outgoing.url.scheme}://{outgoing.url.host}{outgoing.url.path}")

        retrieved_at = utcnow()
        try:
            request = prepared or adapter.build_request(connector, request_parameters, self.settings)
            request_params = {key: value for key, value in request.params.items() if value is not None}
            timeout = min(connector.timeout_seconds, self.settings.live_data_timeout_seconds)
            limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
            max_bytes = min(connector.max_response_bytes, self.settings.live_data_max_response_bytes)
            async with httpx.AsyncClient(
                timeout=timeout,
                # SC-RESEARCH-SOURCES-01: legal adapters never follow redirects and every dispatch is re-bound.
                follow_redirects=not research,
                event_hooks={"request": [_bound_dispatch]} if research else None,
                transport=self.transport,
                limits=limits,
            ) as client:
                if research:
                    response = await _bounded_research_request(client, request, request_params, max_bytes)
                else:
                    response = await client.request(
                        request.method,
                        request.url,
                        params=request_params,
                        headers=request.headers,
                        json=request.json_body,
                        data=request.data,
                    )
            run.http_status = response.status_code
            if research:
                run.details_json = {**(run.details_json or {}), "dispatches": dispatched}
                if response.status_code == 429:
                    wait = _retry_after_seconds(response.headers.get("retry-after"), utcnow())
                    run.details_json = {**run.details_json,
                                        "throttled_until": (utcnow() + timedelta(seconds=wait)).isoformat()}
                    # A08: throttled is not "unavailable": the caller gets 429 with the provider's wait.
                    raise LiveDataRuntimeError("Provider throttled this request; retry later.", 429, retry_after=wait)
                if response.status_code >= 500:
                    raise LiveDataRuntimeError(f"Provider unavailable (HTTP {response.status_code}).", 503,
                                               retry_after=UPSTREAM_DEFAULT_COOLDOWN_SECONDS)
            response.raise_for_status()
            if len(response.content) > max_bytes:
                raise LiveDataRuntimeError(
                    f"Upstream response exceeded the {max_bytes}-byte connector limit.", 502
                )

            raw_payload, normalized = adapter.normalize(
                response,
                connector=connector,
                parameters=request_parameters,
                retrieved_at=retrieved_at,
            )
            raw_hash = hashlib.sha256(response.content).hexdigest()
            if research:
                raw_payload = scrub_secrets(raw_payload, secrets)
                if isinstance(raw_payload, list) and any(isinstance(r, dict) and int(r.get("status") or 0) == 429 for r in raw_payload):
                    # A03: CourtListener reports citations over its throttle as per-citation 429s inside a 200.
                    run.details_json = {**(run.details_json or {}), "citation_throttled": True, "throttled_until": (
                        utcnow() + timedelta(seconds=UPSTREAM_DEFAULT_COOLDOWN_SECONDS)).isoformat()}
            run.raw_content_hash = raw_hash
            run.records_received = len(normalized)

            raw_limit = self.settings.live_data_raw_payload_max_bytes
            serialized_raw = json.dumps(raw_payload, sort_keys=True, default=str).encode("utf-8")
            truncated = len(serialized_raw) > raw_limit
            stored_payload = (
                raw_payload
                if not truncated
                else {
                    "truncated": True,
                    "reason": "raw_payload_exceeds_storage_limit",
                    "original_size_bytes": len(serialized_raw),
                    "content_hash": raw_hash,
                    "preview": scrub_secrets(response.text[: min(4096, len(response.text))], secrets),
                }
            )
            raw = LiveDataRawRecord(
                connector_id=connector.id,
                ingestion_run_id=run.id,
                source_record_id="response",
                media_type=response.headers.get("content-type", "application/octet-stream").split(";")[0],
                payload_json=stored_payload,
                content_hash=raw_hash,
                size_bytes=len(response.content),
                truncated=truncated,
                retrieved_at=retrieved_at,
            )
            db.add(raw)
            db.flush()

            # A02: research-source records are never persisted public; they are served only through the
            # service-authenticated /v1/research-sources routes, under the rights-aware serving decision.
            public_records = bool(connector.configuration_json.get("public_records", True)) and not research
            created = 0
            updated = 0
            rejected = 0
            legal_created = 0
            legal_updated = 0
            scientific_created = 0
            scientific_updated = 0
            economic_created = 0
            economic_updated = 0
            fabric_series_created = 0
            fabric_points_created = 0
            fabric_features_created = 0
            fabric_assets_created = 0
            fabric_stac_collections_created = 0
            fabric_stac_items_created = 0
            fabric_map_layers_created = 0
            scientific_domain_bindings_refreshed = 0
            changed_observations = []
            for item in normalized:
                try:
                    item.observed_at = ensure_utc(item.observed_at)
                    if item.published_at is not None:
                        item.published_at = ensure_utc(item.published_at)
                    record_id = observation_id(connector.id, item)
                    existing = db.get(LiveDataObservation, record_id)
                    values = {
                        "connector_id": connector.id,
                        "source_id": source.id,
                        "raw_record_id": raw.id,
                        "source_record_id": item.source_record_id,
                        "domain": item.domain,
                        "metric": item.metric,
                        "value_number": item.value_number,
                        "value_text": item.value_text,
                        "unit": item.unit,
                        "geometry_json": item.geometry,
                        "dimensions_json": item.dimensions,
                        "observed_at": item.observed_at,
                        "published_at": item.published_at,
                        "retrieved_at": retrieved_at,
                        "freshness_status": classify_freshness(
                            item.freshness_status,
                            observed_at=item.observed_at,
                            retrieved_at=retrieved_at,
                            freshness_window_seconds=connector.freshness_window_seconds,
                        ),
                        "quality_status": item.quality_status,
                        "license_name": source.license_name,
                        "attribution": source.attribution,
                        "methodology_url": item.methodology_url or source.documentation_url,
                        "raw_record_hash": raw_hash,
                        "metadata_json": item.metadata,
                        "public": bool(item.public and connector.public and source.public and public_records),
                    }
                    if existing is None:
                        observation_record = LiveDataObservation(id=record_id, **values)
                        db.add(observation_record)
                        created += 1
                    else:
                        observation_record = existing
                        for key, value in values.items():
                            setattr(observation_record, key, value)
                        db.add(observation_record)
                        updated += 1
                    db.flush()
                    changed_observations.append(observation_record)
                    # A02: research-source records are not projected into the data fabric (time series, points,
                    # features), whose routes are outside the research-source service boundary.
                    if self.settings.data_fabric_enabled and self.settings.data_fabric_auto_materialize and not research:
                        fabric_counts = materialize_observation(db, observation_record)
                        fabric_series_created += fabric_counts["series_created"]
                        fabric_points_created += fabric_counts["points_created"]
                        fabric_features_created += fabric_counts["features_created"]

                    if item.legal_record:
                        legal = dict(item.legal_record)
                        legal_metadata = legal.pop("metadata", {})
                        record_type = str(legal.get("record_type") or "un_official_document")
                        legal_id = international_law_record_id(connector.id, item.source_record_id, record_type)
                        legal_existing = db.get(InternationalLawRecord, legal_id)
                        legal_values = {
                            "connector_id": connector.id,
                            "source_id": source.id,
                            "raw_record_id": raw.id,
                            "source_record_id": item.source_record_id,
                            "record_type": record_type,
                            "authority_level": str(legal.get("authority_level") or "official_report"),
                            "title": str(legal.get("title") or item.value_text or item.source_record_id),
                            "official_symbol": legal.get("official_symbol"),
                            "issuing_body": legal.get("issuing_body"),
                            "legal_body": legal.get("legal_body"),
                            "jurisdiction": str(legal.get("jurisdiction") or "international"),
                            "legal_status": str(legal.get("legal_status") or "official_record"),
                            "adoption_date": ensure_utc(legal["adoption_date"]) if legal.get("adoption_date") else None,
                            "publication_date": ensure_utc(legal["publication_date"]) if legal.get("publication_date") else item.published_at,
                            "entry_into_force_date": ensure_utc(legal["entry_into_force_date"]) if legal.get("entry_into_force_date") else None,
                            "languages_json": list(legal.get("languages") or []),
                            "countries_json": list(legal.get("countries") or []),
                            "subjects_json": list(legal.get("subjects") or []),
                            "related_instruments_json": list(legal.get("related_instruments") or []),
                            "related_cases_json": list(legal.get("related_cases") or []),
                            "related_resolutions_json": list(legal.get("related_resolutions") or []),
                            "related_sdg_targets_json": list(legal.get("related_sdg_targets") or []),
                            "canonical_source_url": legal.get("canonical_source_url"),
                            "citation": legal.get("citation"),
                            "summary": legal.get("summary"),
                            "license_name": source.license_name,
                            "attribution": source.attribution,
                            "content_hash": hashlib.sha256(json.dumps({**legal, "metadata": legal_metadata}, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
                            "metadata_json": legal_metadata,
                            "public": bool(item.public and connector.public and source.public and public_records),
                        }
                        if legal_existing is None:
                            db.add(InternationalLawRecord(id=legal_id, **legal_values))
                            legal_created += 1
                        else:
                            for key, value in legal_values.items():
                                setattr(legal_existing, key, value)
                            db.add(legal_existing)
                            legal_updated += 1

                    if item.economic_record:
                        economic = dict(item.economic_record)
                        economic_metadata = economic.pop("metadata", {})
                        record_type = str(economic.get("record_type") or "official_statistic")
                        economic_id = economic_data_record_id(connector.id, item.source_record_id, record_type)
                        economic_existing = db.get(EconomicDataRecord, economic_id)
                        def economic_date(name, fallback=None):
                            value = economic.get(name)
                            return ensure_utc(value) if isinstance(value, datetime) else fallback
                        economic_values = {
                            "connector_id": connector.id,
                            "source_id": source.id,
                            "raw_record_id": raw.id,
                            "source_record_id": item.source_record_id,
                            "record_type": record_type,
                            "subject": str(economic.get("subject") or item.domain or "economics"),
                            "indicator_code": economic.get("indicator_code"),
                            "indicator_name": economic.get("indicator_name"),
                            "dataset_id": economic.get("dataset_id"),
                            "geography_code": economic.get("geography_code"),
                            "geography_name": economic.get("geography_name"),
                            "counterpart_code": economic.get("counterpart_code"),
                            "period": economic.get("period"),
                            "period_start": economic_date("period_start", item.observed_at),
                            "period_end": economic_date("period_end"),
                            "frequency": economic.get("frequency"),
                            "value_number": economic.get("value_number", item.value_number),
                            "value_text": economic.get("value_text", item.value_text),
                            "unit": economic.get("unit", item.unit),
                            "multiplier": economic.get("multiplier"),
                            "seasonal_adjustment": economic.get("seasonal_adjustment"),
                            "price_basis": economic.get("price_basis"),
                            "status": str(economic.get("status") or "official_release"),
                            "release_name": economic.get("release_name"),
                            "vintage_date": economic_date("vintage_date"),
                            "published_at": economic_date("published_at", item.published_at),
                            "dimensions_json": dict(economic.get("dimensions") or item.dimensions or {}),
                            "notes": economic.get("notes"),
                            "source_url": economic.get("source_url"),
                            "license_name": source.license_name,
                            "attribution": source.attribution,
                            "content_hash": hashlib.sha256(json.dumps({**economic, "metadata": economic_metadata}, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
                            "metadata_json": economic_metadata,
                            "public": bool(item.public and connector.public and source.public and public_records),
                        }
                        if economic_existing is None:
                            db.add(EconomicDataRecord(id=economic_id, **economic_values))
                            economic_created += 1
                        else:
                            for key, value in economic_values.items(): setattr(economic_existing, key, value)
                            db.add(economic_existing)
                            economic_updated += 1

                    if item.scientific_record:
                        science = dict(item.scientific_record)
                        science_metadata = science.pop("metadata", {})
                        record_type = str(science.get("record_type") or "scientific_dataset")
                        science_id = scientific_data_record_id(connector.id, item.source_record_id, record_type)
                        science_existing = db.get(ScientificDataRecord, science_id)
                        def science_date(name, fallback=None):
                            value = science.get(name)
                            return ensure_utc(value) if isinstance(value, datetime) else fallback
                        science_values = {
                            "connector_id": connector.id,
                            "source_id": source.id,
                            "raw_record_id": raw.id,
                            "source_record_id": item.source_record_id,
                            "record_type": record_type,
                            "discipline": str(science.get("discipline") or item.domain or "science"),
                            "title": str(science.get("title") or item.value_text or item.source_record_id),
                            "summary": science.get("summary"),
                            "dataset_id": science.get("dataset_id"),
                            "collection": science.get("collection"),
                            "mission": science.get("mission"),
                            "instrument": science.get("instrument"),
                            "target": science.get("target"),
                            "doi": science.get("doi"),
                            "access_url": science.get("access_url"),
                            "landing_page_url": science.get("landing_page_url"),
                            "geometry_json": science.get("geometry") or item.geometry,
                            "observation_start": science_date("observation_start", item.observed_at),
                            "observation_end": science_date("observation_end"),
                            "published_at": science_date("published_at", item.published_at),
                            "identifiers_json": dict(science.get("identifiers") or {}),
                            "keywords_json": list(science.get("keywords") or []),
                            "variables_json": list(science.get("variables") or []),
                            "file_formats_json": list(science.get("file_formats") or []),
                            "quality_status": str(science.get("quality_status") or item.quality_status),
                            "license_name": source.license_name,
                            "attribution": source.attribution,
                            "content_hash": hashlib.sha256(json.dumps({**science, "metadata": science_metadata}, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
                            "metadata_json": science_metadata,
                            "public": bool(item.public and connector.public and source.public and public_records),
                        }
                        if science_existing is None:
                            science_record = ScientificDataRecord(id=science_id, **science_values)
                            db.add(science_record)
                            scientific_created += 1
                        else:
                            science_record = science_existing
                            for key, value in science_values.items():
                                setattr(science_record, key, value)
                            db.add(science_record)
                            scientific_updated += 1
                        db.flush()
                        if self.settings.data_fabric_enabled and self.settings.data_fabric_auto_materialize:
                            science_fabric_counts = materialize_scientific_record(db, science_record)
                            fabric_assets_created += science_fabric_counts["assets_created"]
                            fabric_stac_collections_created += science_fabric_counts["stac_collections_created"]
                            fabric_stac_items_created += science_fabric_counts["stac_items_created"]
                            fabric_features_created += science_fabric_counts["features_created"]
                            fabric_map_layers_created += science_fabric_counts["map_layers_created"]
                        if self.settings.scientific_service_fabric_enabled:
                            scientific_domain_bindings_refreshed += materialize_record_binding(db, science_record)
                except Exception:
                    rejected += 1

            run.records_created = created
            run.records_updated = updated
            run.records_rejected = rejected
            run.status = "completed" if rejected == 0 else "completed_with_rejections"
            run.completed_at = utcnow()
            prior_details = dict(run.details_json or {}) if research else {}
            run.details_json = {
                **prior_details,
                "adapter": connector.adapter,
                "request_url": str(response.request.url).split("?")[0],
                "raw_record_id": raw.id,
                "raw_payload_truncated": truncated,
                "international_law_records_created": legal_created,
                "international_law_records_updated": legal_updated,
                "scientific_data_records_created": scientific_created,
                "scientific_data_records_updated": scientific_updated,
                "economic_data_records_created": economic_created,
                "economic_data_records_updated": economic_updated,
                "fabric_time_series_created": fabric_series_created,
                "fabric_time_series_points_created": fabric_points_created,
                "fabric_geospatial_features_created": fabric_features_created,
                "fabric_scientific_assets_created": fabric_assets_created,
                "fabric_stac_collections_created": fabric_stac_collections_created,
                "fabric_stac_items_created": fabric_stac_items_created,
                "fabric_map_layers_created": fabric_map_layers_created,
                "scientific_domain_bindings_refreshed": scientific_domain_bindings_refreshed,
            }
            connector.last_health_status = "operational"
            connector.last_health_checked_at = run.completed_at
            connector.last_success_at = run.completed_at
            connector.last_error = None
            db.add_all([run, connector])
            db.commit()
            db.refresh(run)
            humanitarian_materialized = 0
            if self.settings.humanitarian_fabric_enabled and self.settings.humanitarian_auto_materialize and not research:
                for observation in changed_observations:
                    try:
                        materialized, _reason = materialize_live_observation(db, observation)
                        if materialized is not None:
                            humanitarian_materialized += 1
                    except Exception:
                        # Humanitarian semantic materialization is an additive evidence projection.
                        # A mapping failure must never roll back successful source ingestion.
                        pass
                if humanitarian_materialized:
                    run.details_json = {**(run.details_json or {}), "humanitarian_conditions_materialized": humanitarian_materialized}
                    db.add(run)
                    db.commit()
                    db.refresh(run)
            try:
                emit_event(
                    db,
                    "connector.ingestion.completed",
                    "live_data_connector",
                    connector.id,
                    {
                        "run_id": run.id,
                        "status": run.status,
                        "records_received": run.records_received,
                        "records_created": run.records_created,
                        "records_updated": run.records_updated,
                        "records_rejected": run.records_rejected,
                    },
                    public=bool(connector.public and source.public) and not research,
                )
                for observation in changed_observations if not research else []:  # A02: no alert projection
                    evaluate_alerts(db, observation)
            except Exception:
                # Reliability-event emission must never roll back a successful source ingestion.
                pass
            return run
        except LiveDataRuntimeError as exc:
            self._record_failure(db, connector, run, exc.detail)
            raise
        except httpx.HTTPStatusError as exc:
            detail = f"Upstream returned HTTP {exc.response.status_code}."
            self._record_failure(db, connector, run, detail)
            raise LiveDataRuntimeError(detail, 502) from exc
        except httpx.HTTPError as exc:
            detail = f"Upstream connection failed: {exc.__class__.__name__}."
            self._record_failure(db, connector, run, detail)
            raise LiveDataRuntimeError(detail, 502) from exc
        except (ValueError, TypeError, ET.ParseError) as exc:
            detail = f"Connector validation failed: {exc}"
            self._record_failure(db, connector, run, detail)
            raise LiveDataRuntimeError(detail, 422) from exc
        except Exception as exc:
            detail = f"Connector ingestion failed: {exc.__class__.__name__}."
            self._record_failure(db, connector, run, detail)
            raise LiveDataRuntimeError(detail, 500) from exc

    @staticmethod
    def _record_failure(
        db: Session,
        connector: LiveDataConnector,
        run: LiveDataIngestionRun,
        detail: str,
    ) -> None:
        now = utcnow()
        run.status = "failed"
        run.error_message = detail[:10000]
        run.completed_at = now
        connector.last_health_status = "degraded"
        connector.last_health_checked_at = now
        connector.last_failure_at = now
        connector.last_error = detail[:10000]
        db.add_all([run, connector])
        db.commit()


def get_source_or_404(db: Session, source_id: str) -> LiveDataSource:
    source = db.get(LiveDataSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Live-data source not found.")
    return source


def get_connector_or_404(db: Session, connector_id: str) -> LiveDataConnector:
    connector = db.get(LiveDataConnector, connector_id)
    if connector is None:
        raise HTTPException(status_code=404, detail="Live-data connector not found.")
    return connector


def research_connector_ids():
    """A02: connectors that execute credentialed research-source adapters. Their runs, raw payloads, observations
    and legal records are excluded from the generic live-data / international-law routes (internal and public)."""
    return select(LiveDataConnector.id).where(LiveDataConnector.adapter.in_(sorted(RESEARCH_SOURCE_ADAPTERS)))


def is_research_connector(db: Session, connector_id: str | None) -> bool:
    connector = db.get(LiveDataConnector, connector_id) if connector_id else None
    return bool(connector and connector.adapter in RESEARCH_SOURCE_ADAPTERS)


def get_run_or_404(db: Session, run_id: str) -> LiveDataIngestionRun:
    run = db.get(LiveDataIngestionRun, run_id)
    if run is None or is_research_connector(db, run.connector_id):
        raise HTTPException(status_code=404, detail="Live-data ingestion run not found.")
    return run


def get_observation_or_404(
    db: Session, observation_id_value: str, *, public_only: bool = False
) -> LiveDataObservation:
    observation = db.get(LiveDataObservation, observation_id_value)
    if observation is None or (public_only and not observation.public) or is_research_connector(db, observation.connector_id):
        raise HTTPException(status_code=404, detail="Live-data observation not found.")
    return observation


def list_sources(
    db: Session,
    *,
    active: bool | None = True,
    review_status: str | None = None,
    public_only: bool = False,
) -> list[LiveDataSource]:
    statement = select(LiveDataSource)
    if active is not None:
        statement = statement.where(LiveDataSource.active == active)
    if review_status:
        statement = statement.where(LiveDataSource.review_status == review_status)
    if public_only:
        statement = statement.where(LiveDataSource.public.is_(True))
    return list(db.scalars(statement.order_by(LiveDataSource.name)).all())


def list_connectors(
    db: Session,
    *,
    domain: str | None = None,
    source_id: str | None = None,
    enabled: bool | None = True,
    public_only: bool = False,
) -> list[LiveDataConnector]:
    statement = select(LiveDataConnector)
    if domain:
        statement = statement.where(LiveDataConnector.domain == domain)
    if source_id:
        statement = statement.where(LiveDataConnector.source_id == source_id)
    if enabled is not None:
        statement = statement.where(LiveDataConnector.enabled == enabled)
    if public_only:
        statement = statement.where(LiveDataConnector.public.is_(True))
    return list(db.scalars(statement.order_by(LiveDataConnector.domain, LiveDataConnector.name)).all())


def list_runs(
    db: Session,
    *,
    connector_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[LiveDataIngestionRun], int]:
    filters = [LiveDataIngestionRun.connector_id.not_in(research_connector_ids())]
    if connector_id:
        filters.append(LiveDataIngestionRun.connector_id == connector_id)
    if status:
        filters.append(LiveDataIngestionRun.status == status)
    base = select(LiveDataIngestionRun)
    count_statement = select(func.count()).select_from(LiveDataIngestionRun)
    if filters:
        base = base.where(and_(*filters))
        count_statement = count_statement.where(and_(*filters))
    total = int(db.scalar(count_statement) or 0)
    items = list(
        db.scalars(
            base.order_by(desc(LiveDataIngestionRun.started_at)).limit(limit).offset(offset)
        ).all()
    )
    return items, total


def list_observations(
    db: Session,
    *,
    connector_id: str | None = None,
    source_id: str | None = None,
    domain: str | None = None,
    metric: str | None = None,
    freshness_status: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    public_only: bool = False,
    latest_per_metric: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[LiveDataObservation], int]:
    filters = [LiveDataObservation.connector_id.not_in(research_connector_ids())]
    if connector_id:
        filters.append(LiveDataObservation.connector_id == connector_id)
    if source_id:
        filters.append(LiveDataObservation.source_id == source_id)
    if domain:
        filters.append(LiveDataObservation.domain == domain)
    if metric:
        filters.append(LiveDataObservation.metric == metric)
    if freshness_status:
        filters.append(LiveDataObservation.freshness_status == freshness_status)
    if start:
        filters.append(LiveDataObservation.observed_at >= start)
    if end:
        filters.append(LiveDataObservation.observed_at <= end)
    if public_only:
        filters.append(LiveDataObservation.public.is_(True))

    base = select(LiveDataObservation)
    count_statement = select(func.count()).select_from(LiveDataObservation)
    if filters:
        base = base.where(and_(*filters))
        count_statement = count_statement.where(and_(*filters))
    if latest_per_metric:
        # Portable correlated subquery that works on SQLite and PostgreSQL.
        latest = (
            select(func.max(LiveDataObservation.observed_at))
            .where(LiveDataObservation.metric == metric)
            .scalar_subquery()
        ) if metric else None
        if latest is not None:
            base = base.where(LiveDataObservation.observed_at == latest)
    total = int(db.scalar(count_statement) or 0)
    items = list(
        db.scalars(
            base.order_by(desc(LiveDataObservation.observed_at), LiveDataObservation.metric)
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def live_data_stats(db: Session) -> dict[str, Any]:
    def count(model) -> int:
        return int(db.scalar(select(func.count()).select_from(model)) or 0)

    domain_rows = db.execute(
        select(LiveDataConnector.domain, func.count(LiveDataConnector.id))
        .group_by(LiveDataConnector.domain)
        .order_by(LiveDataConnector.domain)
    ).all()
    freshness_rows = db.execute(
        select(LiveDataObservation.freshness_status, func.count(LiveDataObservation.id))
        .group_by(LiveDataObservation.freshness_status)
        .order_by(LiveDataObservation.freshness_status)
    ).all()
    return {
        "sources": count(LiveDataSource),
        "connectors": count(LiveDataConnector),
        "ingestion_runs": count(LiveDataIngestionRun),
        "raw_records": count(LiveDataRawRecord),
        "observations": count(LiveDataObservation),
        "connectors_by_domain": {key: int(value) for key, value in domain_rows},
        "observations_by_freshness": {key: int(value) for key, value in freshness_rows},
    }


def observation_provenance(db: Session, observation: LiveDataObservation) -> dict[str, Any]:
    source = db.get(LiveDataSource, observation.source_id)
    connector = db.get(LiveDataConnector, observation.connector_id)
    raw = db.get(LiveDataRawRecord, observation.raw_record_id) if observation.raw_record_id else None
    run = db.get(LiveDataIngestionRun, raw.ingestion_run_id) if raw else None
    return {
        "observation_id": observation.id,
        "source_record_id": observation.source_record_id,
        "source": source,
        "connector": connector,
        "ingestion_run": run,
        "raw_record": {
            "id": raw.id,
            "content_hash": raw.content_hash,
            "media_type": raw.media_type,
            "size_bytes": raw.size_bytes,
            "truncated": raw.truncated,
            "retrieved_at": raw.retrieved_at,
        } if raw else None,
        "lineage": {
            "observed_at": observation.observed_at,
            "published_at": observation.published_at,
            "retrieved_at": observation.retrieved_at,
            "raw_record_hash": observation.raw_record_hash,
            "license_name": observation.license_name,
            "attribution": observation.attribution,
            "methodology_url": observation.methodology_url,
            "quality_status": observation.quality_status,
            "freshness_status": observation.freshness_status,
        },
    }
