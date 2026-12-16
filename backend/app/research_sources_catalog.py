"""SC-RESEARCH-SOURCES-01 live-data catalog entries. Seeded only when SC_CORE_RESEARCH_SOURCES_ENABLED is true, and
seeded DISABLED: an operator enables each connector after its credential is configured and (for CourtListener) the
provider terms have been reviewed. The CourtListener source stays in PENDING_TERMS_REVIEW, which the strict
free-source gate refuses, until the owner records the review."""
from __future__ import annotations

from datetime import datetime, timezone

REVIEWED_AT = datetime(2026, 12, 13, tzinfo=timezone.utc)

RESEARCH_SOURCE_LIVE_DATA_SOURCES: list[dict] = [
    {
        "id": "courtlistener", "name": "CourtListener", "organization": "Free Law Project",
        "description": "US federal and state case law, citations and the RECAP archive of federal court dockets and filings.",
        "homepage_url": "https://www.courtlistener.com/", "documentation_url": "https://www.courtlistener.com/help/api/rest/",
        "license_name": "CourtListener terms (review pending); bulk data Public Domain Mark 1.0",
        "license_url": "https://www.courtlistener.com/terms/", "attribution": "CourtListener, Free Law Project",
        "access_cost": "free", "credit_card_required": False, "api_key_requirement": "free_registration",
        "commercial_use_status": "terms_review_required", "redistribution_status": "terms_review_required",
        "automated_access_status": "allowed_via_documented_api_with_token",
        "rate_limit_summary": "Default 5/min, 50/h, 125/day per account; one account per organisation. RECAP Fetch (PACER purchases) prohibited.",
        "review_status": "PENDING_TERMS_REVIEW", "last_reviewed_at": REVIEWED_AT,
        "metadata": {"official": False, "domain": "legal_us", "program": "SC-RESEARCH-SOURCES-01"},
    },
    {
        "id": "govinfo", "name": "GovInfo", "organization": "U.S. Government Publishing Office",
        "description": "Official US federal publications: court opinions, bills, public laws, statutes, US Code, CFR, Federal Register.",
        "homepage_url": "https://www.govinfo.gov/", "documentation_url": "https://api.govinfo.gov/docs/",
        "license_name": "US Government works (17 U.S.C. 105); third-party material excepted",
        "license_url": "https://www.govinfo.gov/about/policies", "attribution": "U.S. Government Publishing Office, GovInfo",
        "access_cost": "free", "credit_card_required": False, "api_key_requirement": "free_registration",
        "commercial_use_status": "allowed", "redistribution_status": "allowed",
        "automated_access_status": "allowed_via_documented_api_with_key",
        "rate_limit_summary": "api.data.gov key: 36,000/h; SC self-limits to 1,000/h. Bulk via bulkdata, not the API.",
        "review_status": "APPROVED_WITH_ATTRIBUTION", "last_reviewed_at": REVIEWED_AT,
        "metadata": {"official": True, "domain": "legal_us", "program": "SC-RESEARCH-SOURCES-01"},
    },
]

_CL_BUDGET = {"per_minute": 5, "per_hour": 50, "per_day": 125, "shared_budget_group": "courtlistener-account"}

RESEARCH_SOURCE_LIVE_DATA_CONNECTORS: list[dict] = [
    {
        "id": "courtlistener.opinions-search", "source_id": "courtlistener", "name": "CourtListener opinion search",
        "domain": "legal_us", "description": "Owner-triggered search of judicial opinions; results persisted as legal records.",
        "adapter": "courtlistener_search_v4", "base_url": "https://www.courtlistener.com/api/rest/v4/search/",
        "refresh_policy": "manual", "freshness_window_seconds": 2592000, "enabled": False, "status": "disabled",
        "capabilities": ["case_law", "judicial_opinions", "search", "legal_authority"],
        "configuration": {"required_parameters": ["query"], "result_type": "o", "request_budget": _CL_BUDGET},
    },
    {
        "id": "courtlistener.recap-search", "source_id": "courtlistener", "name": "RECAP archive docket search",
        "domain": "legal_us", "description": "Owner-triggered search of federal dockets and filings already in the free RECAP archive.",
        "adapter": "courtlistener_search_v4", "base_url": "https://www.courtlistener.com/api/rest/v4/search/",
        "refresh_policy": "manual", "freshness_window_seconds": 604800, "enabled": False, "status": "disabled",
        "capabilities": ["court_dockets", "court_filings", "search"],
        "configuration": {"required_parameters": ["query"], "result_type": "r", "request_budget": _CL_BUDGET},
    },
    {
        "id": "courtlistener.citation-lookup", "source_id": "courtlistener", "name": "CourtListener citation lookup",
        "domain": "legal_us", "description": "Verifies reporter citations in a text against CourtListener clusters.",
        "adapter": "courtlistener_citation_lookup_v4", "base_url": "https://www.courtlistener.com/api/rest/v4/citation-lookup/",
        "refresh_policy": "manual", "freshness_window_seconds": 2592000, "enabled": False, "status": "disabled",
        "capabilities": ["citation_verification", "case_law"],
        "configuration": {"required_parameters": ["text"], "request_budget": _CL_BUDGET},
    },
    {
        "id": "govinfo.search", "source_id": "govinfo", "name": "GovInfo search",
        "domain": "legal_us", "description": "Owner-triggered search of official US federal publications; results persisted as legal records.",
        "adapter": "govinfo_search_v1", "base_url": "https://api.govinfo.gov/search",
        "refresh_policy": "manual", "freshness_window_seconds": 604800, "enabled": False, "status": "disabled",
        "capabilities": ["legislation", "regulation", "court_opinions", "official_documents", "search"],
        "configuration": {"required_parameters": ["query"], "request_budget": {"per_hour": 1000, "per_day": 10000}},
    },
]
