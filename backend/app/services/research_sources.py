"""SC-RESEARCH-SOURCES-01: the shared external research source framework (Core authority).

Core governs the framework: one normalized record contract (``sc.core.research-source-record.v1``), the provider
registrations (built on ``sc.core.external-provider-registry.v1`` records, unchanged), declared rate policies,
prohibited operations, and a conformance check every executor's output must pass.

Execution is split by domain (owner decision 2026-12-13):
* Core live-data runtime executes legal and official sources (CourtListener, RECAP archive read-only, GovInfo);
* Library backend executes bibliographic sources (Open Library) and hosts unified discovery.

Boundaries kept from the provider registry: a record is not evidence, registration is not connectivity, provider
agreement is not truth, and nothing here mutates a graph. Metadata availability and full-text/filing availability
are separate fields and are never inferred from each other.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from functools import lru_cache
import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .external_provider_registry import (
    AuthenticationMode,
    EndpointProtocol,
    ExternalProviderRecord,
    ProviderAuthorityScope,
    ProviderCapability,
    ProviderEndpoint,
    ProviderKind,
    ProviderLifecycleState,
    ProviderUsagePolicy,
)

RECORD_CONTRACT = "sc.core.research-source-record.v1"
# A04: the contract is versioned by revision. Revision 1.1 is additive (provenance cache status and supporting lookups,
# GovInfo legal identifiers); every executor and consumer vendors the exported vectors for the revision it implements.
RECORD_CONTRACT_REVISION = "1.1"
FRAMEWORK_CONTRACT = "sc.core.research-source-framework.v1"
REGISTRY_CONTRACT = "sc.core.external-provider-registry.v1"


class RecordClass(str, Enum):
    bibliographic_work = "bibliographic-work"
    bibliographic_edition = "bibliographic-edition"
    judicial_opinion = "judicial-opinion"
    court_docket = "court-docket"
    court_filing = "court-filing"
    legislation = "legislation"
    regulation = "regulation"
    official_document = "official-document"


class AccessState(str, Enum):
    """What a reader can open, independent of what metadata exists."""
    metadata_only = "metadata-only"                    # catalogue/registry record only
    full_text_public = "full-text-public"              # complete text openly readable
    full_text_borrowable = "full-text-borrowable"      # controlled digital lending (account/loan)
    full_text_restricted = "full-text-restricted"      # print-disabled or otherwise restricted
    filing_available_free = "filing-available-free"    # court filing already in a free archive (RECAP)
    filing_not_in_archive = "filing-not-in-archive"    # exists only behind PACER fees; never fetched or linked
    unknown = "unknown"


OPENABLE = {AccessState.full_text_public, AccessState.full_text_borrowable, AccessState.full_text_restricted,
            AccessState.filing_available_free}

# Identifier precedence used for deduplication, per record class (first present wins).
DEDUP_PRECEDENCE: dict[RecordClass, tuple[str, ...]] = {
    RecordClass.bibliographic_edition: ("isbn13", "oclc", "lccn", "openlibrary_edition"),
    RecordClass.bibliographic_work: ("openlibrary_work",),
    RecordClass.judicial_opinion: ("courtlistener_cluster", "reporter_citation", "govinfo_granule", "govinfo_package"),
    RecordClass.court_docket: ("courtlistener_docket",),
    RecordClass.court_filing: ("courtlistener_recap_document", "pacer_doc_id"),
    RecordClass.legislation: ("public_law", "private_law", "statutes_at_large", "usc_section", "bill", "govinfo_granule",
                              "govinfo_package"),
    RecordClass.regulation: ("cfr_section", "fr_citation", "fr_doc_number", "govinfo_granule", "govinfo_package"),
    RecordClass.official_document: ("govinfo_granule", "govinfo_package", "doi"),
}

# Class-specific metadata keys that must be present (non-empty) for a record to conform.
REQUIRED_METADATA: dict[RecordClass, tuple[str, ...]] = {
    RecordClass.bibliographic_work: (),
    RecordClass.bibliographic_edition: (),
    RecordClass.judicial_opinion: ("court",),
    RecordClass.court_docket: ("court", "docket_number"),
    RecordClass.court_filing: ("court", "docket_number"),
    RecordClass.legislation: (),
    RecordClass.regulation: (),
    RecordClass.official_document: ("issuing_body",),
}

# Hosts that sell documents (PACER/CM-ECF). No record may link to them: SC never incurs or invites PACER fees.
_FEE_HOSTS = re.compile(r"(^|\.)(pacer\.uscourts\.gov|pacer\.gov|ecf\.[a-z0-9-]+\.uscourts\.gov|pcl\.uscourts\.gov)$", re.I)
_ID_KEY = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def is_fee_bearing_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(_FEE_HOSTS.search(host))


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _https(url: str | None) -> bool:
    return bool(url) and urlparse(url).scheme == "https" and bool(urlparse(url).hostname)


class Contributor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["author", "editor", "judge", "court", "party", "sponsor", "agency", "issuing-body", "contributor"] = "author"
    family: str | None = Field(default=None, max_length=200)
    given: str | None = Field(default=None, max_length=200)
    literal: str | None = Field(default=None, max_length=400)
    identifiers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _named(self):
        if not (self.family or self.literal):
            raise ValueError("contributor needs family or literal name")
        return self


class Access(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: AccessState
    url: str | None = Field(default=None, max_length=2000)
    checked_at: datetime
    basis: str = Field(min_length=3, max_length=300)  # provider field(s) the state was derived from

    @model_validator(mode="after")
    def _consistent(self):
        if self.state in OPENABLE and not _https(self.url):
            raise ValueError(f"access state {self.state.value} requires an https url")
        if self.state == AccessState.filing_not_in_archive and self.url:
            raise ValueError("a filing not in a free archive carries no url (PACER is never linked)")
        if self.url and is_fee_bearing_url(self.url):
            raise ValueError("fee-bearing PACER/CM-ECF urls are prohibited")
        return self


class Rights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    license_label: str = Field(min_length=1, max_length=300)
    attribution: str = Field(min_length=1, max_length=500)
    redistribution: Literal["allowed", "metadata-only", "link-only", "restricted", "unknown"]
    terms_reference: str = Field(min_length=3, max_length=1000)


def _no_credentials(endpoint: str) -> None:
    lowered = endpoint.lower()
    if any(f"{k}=" in lowered for k in ("api_key", "token", "apikey", "key")) or "@" in (urlparse(endpoint).netloc or ""):
        raise ValueError("provenance endpoint must not carry credentials")


class SupportingLookup(BaseModel):
    """A04: a further provider response that supplied part of the record (author names, access), with its own digest."""
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["author-names", "access", "author-names-and-access"]
    endpoint: str = Field(min_length=8, max_length=2000)
    retrieved_at: datetime
    response_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _no_secrets(self):
        _no_credentials(self.endpoint)
        return self


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=3, max_length=120)
    executor: Literal["core-live-data", "library-backend"]
    executor_version: str = Field(min_length=1, max_length=80)
    endpoint: str = Field(min_length=8, max_length=2000)  # the final endpoint that returned the body
    retrieved_at: datetime                                # when that body was retrieved (not when it was served)
    response_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # sha256 of that body
    connector_run_id: str | None = Field(default=None, max_length=80)
    cache_status: Literal["network", "fresh-cache", "stale-cache"] | None = None
    supporting_lookups: list[SupportingLookup] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _no_secrets(self):
        if not _https(self.endpoint):
            raise ValueError("provenance endpoint must be an https url")
        _no_credentials(self.endpoint)
        return self


class Relationship(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relation: Literal["edition-of", "has-edition", "authored-by", "about-subject", "cites", "cited-by", "filed-in",
                      "decided-in", "amends", "codified-at", "implements", "same-as"]
    target_class: RecordClass | Literal["person", "subject", "court", "publication"]
    target_identifier: str = Field(min_length=1, max_length=300)


class ResearchSourceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: Literal[RECORD_CONTRACT] = Field(default=RECORD_CONTRACT, alias="schema")
    record_id: str = Field(pattern=r"^rsr:[0-9a-f]{40}$")
    record_class: RecordClass
    provider_id: str = Field(min_length=3, max_length=120)
    title: str = Field(min_length=1, max_length=2000)
    contributors: list[Contributor] = Field(default_factory=list, max_length=200)
    issued: str | None = Field(default=None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
    identifiers: dict[str, str] = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    subjects: list[str] = Field(default_factory=list, max_length=60)
    access: Access
    rights: Rights
    provenance: Provenance
    relationships: list[Relationship] = Field(default_factory=list, max_length=200)
    record_is_not_evidence: Literal[True] = True
    metadata_availability_is_not_full_text: Literal[True] = True

    @model_validator(mode="after")
    def _conform(self):
        for key, value in self.identifiers.items():
            if not _ID_KEY.fullmatch(key) or not str(value).strip():
                raise ValueError(f"invalid identifier {key!r}")
        missing = [k for k in REQUIRED_METADATA[self.record_class] if not self.metadata.get(k)]
        if missing:
            raise ValueError(f"{self.record_class.value} requires metadata: {', '.join(missing)}")
        if self.provenance.provider_id != self.provider_id:
            raise ValueError("provenance provider must match record provider")
        if self.record_id != make_record_id(self.provider_id, self.record_class, self.identifiers):
            raise ValueError("record_id is not the deterministic id for provider, class and identifiers")
        for url in _urls(self.metadata):
            if is_fee_bearing_url(url):
                raise ValueError("fee-bearing PACER/CM-ECF urls are prohibited")
        if self.record_class == RecordClass.bibliographic_edition and "edition_status" in self.metadata:
            if self.metadata["edition_status"] not in ("verified", "unverified"):
                raise ValueError("edition_status must be verified or unverified")
        return self


def _urls(value: Any):
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _urls(item)


def dedup_key(record_class: RecordClass | str, identifiers: dict[str, str]) -> str | None:
    rc = RecordClass(record_class)
    for name in DEDUP_PRECEDENCE[rc]:
        value = str(identifiers.get(name) or "").strip()
        if value:
            return f"{rc.value}|{name}|{value.lower()}"
    return None


def make_record_id(provider_id: str, record_class: RecordClass | str, identifiers: dict[str, str]) -> str:
    """Deterministic: the same provider object always gets the same id, wherever it was retrieved."""
    rc = RecordClass(record_class)
    basis = dedup_key(rc, identifiers) or canonical_json(sorted(identifiers.items()))
    return "rsr:" + hashlib.sha1(f"{provider_id}|{basis}".encode("utf-8")).hexdigest()


def validate_record(payload: dict[str, Any]) -> ResearchSourceRecord:
    return ResearchSourceRecord.model_validate(payload)


# ---------------------------------------------------------------------------------------------------------------
# A02/A05: the rights-aware boundary for serving persisted records to other services (Library proxy, Workspace).
# A record is served only when (1) it still conforms, (2) its provider is registered with this executor, (3) the
# provider's terms are recorded as verified by the owner, (4) the framework flag and that provider's own flag are on
# NOW (so turning a flag off after ingestion withdraws records immediately), and (5) the record's own rights allow
# redistribution of at least its metadata. Anything else is withheld, never repaired.

SERVABLE_REDISTRIBUTION = frozenset({"allowed", "metadata-only", "link-only"})
PROVIDER_FLAGS = {"provider:courtlistener": "research_sources_courtlistener",
                  "provider:courtlistener-recap": "research_sources_courtlistener",
                  "provider:govinfo": "research_sources_govinfo"}


def serving_decision(payload: Any, settings: Any) -> tuple[dict[str, Any] | None, str]:
    """(record, "served") or (None, reason)."""
    if not isinstance(payload, dict):
        return None, "missing-record"
    try:
        record = validate_record(payload)
    except Exception:  # pydantic ValidationError / ValueError
        return None, "non-conforming"
    providers = {p.registry_record.provider_id: p for p in research_source_providers()}
    provider = providers.get(record.provider_id)
    if provider is None or provider.executor != "core-live-data":
        return None, "provider-not-served-by-core"
    if not provider.terms_verified:
        return None, "provider-terms-pending-owner-review"
    flag = PROVIDER_FLAGS.get(record.provider_id)
    if not (getattr(settings, "research_sources_enabled", False) and flag and getattr(settings, flag, False)):
        return None, "provider-disabled"
    if record.rights.redistribution not in SERVABLE_REDISTRIBUTION:
        return None, f"rights-{record.rights.redistribution}"
    return record.model_dump(mode="json", by_alias=True), "served"


def conformance_report(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate executor output: every record must conform; duplicates by dedup key are reported, not merged."""
    results, seen, duplicates = [], {}, []
    for index, payload in enumerate(payloads):
        try:
            record = validate_record(payload)
        except Exception as exc:  # pydantic ValidationError or ValueError
            results.append({"index": index, "ok": False, "error": str(exc)[:2000]})
            continue
        key = dedup_key(record.record_class, record.identifiers)
        if key and key in seen:
            duplicates.append({"index": index, "duplicate_of": seen[key], "dedup_key": key})
        elif key:
            seen[key] = index
        results.append({"index": index, "ok": True, "record_id": record.record_id, "dedup_key": key})
    return {"contract": RECORD_CONTRACT, "records": len(payloads), "conforming": sum(r["ok"] for r in results),
            "results": results, "duplicates": duplicates}


# ---------------------------------------------------------------------------------------------------------------
# Provider registrations (each wraps an unchanged sc.core.external-provider-registry.v1 record)

class RatePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    per_second: float | None = None
    per_minute: int | None = None
    per_hour: int | None = None
    per_day: int | None = None
    basis: str = Field(min_length=3, max_length=500)


class ResearchSourceProvider(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registry_record: ExternalProviderRecord
    executor: Literal["core-live-data", "library-backend"]
    connector_ids: list[str] = Field(default_factory=list)
    record_classes: list[RecordClass] = Field(min_length=1)
    rate_policy: RatePolicy
    serving_mode: Literal["interactive-cached", "persisted-ingestion-owner-live"]
    prohibited_operations: list[str] = Field(default_factory=list)
    credential_setting: str | None = None
    feature_flag: str
    terms_verified: bool
    terms_note: str = Field(min_length=3, max_length=1000)


def _record(provider_id: str, name: str, *, kind: ProviderKind, authority_class: str, scope: str,
            operations: list[tuple[str, list[str]]], auth: AuthenticationMode, endpoint: str,
            usage: ProviderUsagePolicy) -> ExternalProviderRecord:
    return ExternalProviderRecord(
        provider_id=provider_id, display_name=name, kinds=[kind],
        lifecycle_state=ProviderLifecycleState.reference_only,
        description=f"SC-RESEARCH-SOURCES-01 registration for {name}; execution lives in the declared executor.",
        authority_scopes=[ProviderAuthorityScope(authority_id=f"authority:{provider_id}", scope=scope,
                                                 authority_class=authority_class)],
        capabilities=[ProviderCapability(capability_id=f"capability:{provider_id}:{op}", provider_kind=kind,
                                         operation=op, object_types=objects) for op, objects in operations],
        endpoints=[ProviderEndpoint(endpoint_id=f"endpoint:{provider_id}:api", protocol=EndpointProtocol.rest,
                                    endpoint_label=f"{name} public API", authentication_mode=auth,
                                    credential_reference=None if auth == AuthenticationMode.none else f"credential-ref:{provider_id}",
                                    endpoint_uri=endpoint)],
        usage_policy=usage, provider_metadata_version="sc-research-sources-01",
    )


@lru_cache(maxsize=1)
def research_source_providers() -> tuple[ResearchSourceProvider, ...]:
    return (
        ResearchSourceProvider(
            registry_record=_record(
                "provider:openlibrary", "Open Library", kind=ProviderKind.knowledge, authority_class="bibliographic-catalogue",
                scope="Book work, edition and author metadata as catalogued by Open Library (Internet Archive).",
                operations=[("bibliographic-search", ["bibliographic-work"]), ("edition-lookup", ["bibliographic-edition"]),
                            ("isbn-lookup", ["bibliographic-edition"])],
                auth=AuthenticationMode.none, endpoint="https://openlibrary.org/",
                usage=ProviderUsagePolicy(
                    policy_id="usage:provider:openlibrary", license_label="Internet Archive asserts no new copyright; existing rights may apply",
                    commercial_use_status="provider-specific", redistribution_status="provider-specific", attribution_required=True,
                    caching_status="allowed", quota_model="request-limit",
                    terms_reference="https://openlibrary.org/developers/api ; https://openlibrary.org/developers/licensing")),
            executor="library-backend", record_classes=[RecordClass.bibliographic_work, RecordClass.bibliographic_edition],
            rate_policy=RatePolicy(per_second=1.0, basis="1 req/s anonymous, 3 req/s identified (developers/api, 2026-12-09); SC uses 1 req/s"),
            serving_mode="interactive-cached", prohibited_operations=["bulk-harvest", "cover-crawl"],
            feature_flag="SC_LIBRARY_OPENLIBRARY_API", terms_verified=True,
            terms_note="Read 2026-12-13. Cache whenever possible; no bulk via API (use dumps); identify with UA + contact."),
        ResearchSourceProvider(
            registry_record=_record(
                "provider:courtlistener", "CourtListener (Free Law Project)", kind=ProviderKind.knowledge,
                authority_class="legal-research-database",
                scope="US federal and state judicial opinions and citations as published by CourtListener; not an official reporter.",
                operations=[("case-law-search", ["judicial-opinion"]), ("citation-lookup", ["judicial-opinion"])],
                auth=AuthenticationMode.provider_specific, endpoint="https://www.courtlistener.com/api/rest/v4/",
                usage=ProviderUsagePolicy(
                    policy_id="usage:provider:courtlistener", license_label="Unverified via API terms (terms page 403); bulk data marked Public Domain Mark 1.0",
                    commercial_use_status="unknown", redistribution_status="unknown", attribution_required=True,
                    caching_status="allowed", quota_model="request-limit",
                    terms_reference="https://www.courtlistener.com/terms/ (unread: 403) ; wiki.free.law REST v4.7 docs")),
            executor="core-live-data", connector_ids=["courtlistener.opinions-search", "courtlistener.citation-lookup"],
            record_classes=[RecordClass.judicial_opinion],
            rate_policy=RatePolicy(per_minute=5, per_hour=50, per_day=125, basis="Default authenticated limits, REST v4.7 overview"),
            serving_mode="persisted-ingestion-owner-live",
            prohibited_operations=["recap-fetch", "pacer-purchase", "prayers", "recap-upload", "recap-query", "multiple-accounts"],
            credential_setting="SC_CORE_COURTLISTENER_API_TOKEN", feature_flag="SC_CORE_RESEARCH_SOURCES_ENABLED",
            terms_verified=False, terms_note="Owner must read https://www.courtlistener.com/terms/ in a browser before any live ingestion."),
        ResearchSourceProvider(
            registry_record=_record(
                "provider:courtlistener-recap", "RECAP Archive (via CourtListener)", kind=ProviderKind.knowledge,
                authority_class="court-records-archive",
                scope="Federal court dockets and filings already in the free RECAP archive; PACER is never queried or purchased.",
                operations=[("docket-search", ["court-docket", "court-filing"])],
                auth=AuthenticationMode.provider_specific, endpoint="https://www.courtlistener.com/api/rest/v4/",
                usage=ProviderUsagePolicy(
                    policy_id="usage:provider:courtlistener-recap", license_label="Unverified via API terms; court records are public records",
                    commercial_use_status="unknown", redistribution_status="unknown", attribution_required=True,
                    caching_status="allowed", quota_model="request-limit",
                    terms_reference="https://www.courtlistener.com/terms/ (unread: 403) ; wiki.free.law pacer-data/recap docs")),
            executor="core-live-data", connector_ids=["courtlistener.recap-search"],
            record_classes=[RecordClass.court_docket, RecordClass.court_filing],
            rate_policy=RatePolicy(per_minute=5, per_hour=50, per_day=125, basis="Shares the CourtListener account limits"),
            serving_mode="persisted-ingestion-owner-live",
            prohibited_operations=["recap-fetch", "pacer-purchase", "prayers", "recap-upload", "recap-query"],
            credential_setting="SC_CORE_COURTLISTENER_API_TOKEN", feature_flag="SC_CORE_RESEARCH_SOURCES_ENABLED",
            terms_verified=False, terms_note="RECAP Fetch bills the user's PACER account; it is prohibited in code (allow-listed read paths only)."),
        ResearchSourceProvider(
            registry_record=_record(
                "provider:govinfo", "GovInfo (US Government Publishing Office)", kind=ProviderKind.knowledge,
                authority_class="official-government-publisher",
                scope="Official US federal publications: court opinions (USCOURTS), bills, public laws, statutes, US Code, CFR, Federal Register, Congressional Record and others.",
                operations=[("official-document-search", ["judicial-opinion", "legislation", "regulation", "official-document"]),
                            ("package-summary", ["legislation", "regulation", "official-document"])],
                auth=AuthenticationMode.api_key, endpoint="https://api.govinfo.gov/",
                usage=ProviderUsagePolicy(
                    policy_id="usage:provider:govinfo", license_label="US Government works (17 U.S.C. 105); embedded third-party material excepted",
                    commercial_use_status="allowed", redistribution_status="allowed", attribution_required=True,
                    caching_status="allowed", quota_model="request-limit",
                    terms_reference="https://www.govinfo.gov/about/policies ; https://github.com/usgpo/api")),
            executor="core-live-data", connector_ids=["govinfo.search"],
            record_classes=[RecordClass.judicial_opinion, RecordClass.legislation, RecordClass.regulation, RecordClass.official_document],
            rate_policy=RatePolicy(per_hour=1000, per_second=1.0, basis="api.data.gov key allows 36,000/h; SC self-limits to 1,000/h"),
            serving_mode="persisted-ingestion-owner-live", prohibited_operations=["bulk-harvest-via-api"],
            credential_setting="SC_CORE_GOVINFO_API_KEY", feature_flag="SC_CORE_RESEARCH_SOURCES_ENABLED",
            terms_verified=True, terms_note="Read 2026-12-13 (README + policies); give customary credit to the issuing agency."),
    )


def framework_document(enabled: bool) -> dict[str, Any]:
    providers = research_source_providers()
    return {
        "contract": FRAMEWORK_CONTRACT,
        "record_contract": RECORD_CONTRACT,
        "registry_contract": REGISTRY_CONTRACT,
        "enabled": enabled,
        "record_classes": [c.value for c in RecordClass],
        "access_states": [a.value for a in AccessState],
        "dedup_precedence": {k.value: list(v) for k, v in DEDUP_PRECEDENCE.items()},
        "required_metadata": {k.value: list(v) for k, v in REQUIRED_METADATA.items()},
        "providers": [{
            "provider_id": p.registry_record.provider_id,
            "display_name": p.registry_record.display_name,
            "executor": p.executor,
            "connector_ids": p.connector_ids,
            "record_classes": [c.value for c in p.record_classes],
            "capabilities": [c.operation for c in p.registry_record.capabilities],
            "rate_policy": p.rate_policy.model_dump(exclude_none=True),
            "serving_mode": p.serving_mode,
            "prohibited_operations": p.prohibited_operations,
            "credential_setting": p.credential_setting,
            "feature_flag": p.feature_flag,
            "terms_verified": p.terms_verified,
            "terms_note": p.terms_note,
            "usage_policy": p.registry_record.usage_policy.model_dump(mode="json"),
            "registry_fingerprint_sha256": p.registry_record.fingerprint(),
        } for p in providers],
        "boundaries": {
            "record_is_evidence": False,
            "registration_establishes_connectivity": False,
            "metadata_implies_full_text": False,
            "pacer_fees_may_be_incurred": False,
            "graph_mutation_by_framework": False,
        },
    }

