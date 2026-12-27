"""SC-RESEARCH-SOURCES-01: US legal and official-document adapters for the existing live-data runtime.

* CourtListener REST v4 search for judicial opinions (``type=o``) and RECAP-archive dockets (``type=r``);
* CourtListener citation lookup (verification of reporter citations);
* GovInfo search (USCOURTS, BILLS, PLAW, STATUTE, USCODE, CFR, ECFR, FR, CREC, ...).

Every hit becomes a live-data observation carrying a ``legal_record`` (persisted in the existing legal records
table, jurisdiction ``us-federal``/``us-state``) and a conforming ``sc.core.research-source-record.v1`` in
``metadata["research_source_record"]``.

PACER: CourtListener's RECAP Fetch buys documents with the caller's PACER credentials. Only allow-listed read paths
can be requested here; anything else (recap-fetch, prayers, recap-query, recap upload) raises before a request is
built. Filings not already in the free archive are recorded as ``filing-not-in-archive`` with no link.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import re
from typing import Any
from urllib.parse import urlsplit

from .adapters import ConnectorAdapter, ConnectorRequest, NormalizedObservation, parse_datetime
from ..services.research_sources import (
    AccessState,
    RecordClass,
    is_fee_bearing_url,
    make_record_id,
    validate_record,
)

EXECUTOR_VERSION = "4.21.0+sc-research-sources-01"
CL_HOST = "www.courtlistener.com"
CL_STORAGE_HOST = "storage.courtlistener.com"
CL_API = "/api/rest/v4/"
GOVINFO_HOST = "api.govinfo.gov"

# A01 (Codex Phase A): each adapter is bound to ONE exact endpoint — scheme, host, port, method and full path. A prefix
# match is not enough (``/api/rest/v4/search/../recap-fetch/`` and other resources under the API root are refused),
# and the same binding is re-checked on every request the HTTP client actually dispatches (see live_data.ingest).
BOUND_ENDPOINTS: dict[str, tuple[str, str, int, str, bool]] = {
    # adapter_id: (method, host, port, exact path, query string allowed)
    "courtlistener_search_v4": ("GET", CL_HOST, 443, CL_API + "search/", True),
    "courtlistener_citation_lookup_v4": ("POST", CL_HOST, 443, CL_API + "citation-lookup/", False),
    "govinfo_search_v1": ("POST", GOVINFO_HOST, 443, "/search", False),
}
RESEARCH_SOURCE_ADAPTERS = frozenset(BOUND_ENDPOINTS)
CREDENTIAL_SETTINGS = {"courtlistener_search_v4": "courtlistener_api_token",
                       "courtlistener_citation_lookup_v4": "courtlistener_api_token",
                       "govinfo_search_v1": "govinfo_api_key"}

CL_RIGHTS = {"license_label": "CourtListener terms (owner review pending); court opinions are public-domain government edicts",
             "attribution": "CourtListener, Free Law Project", "redistribution": "unknown",
             "terms_reference": "https://www.courtlistener.com/terms/"}
# A05: a GovInfo search hit is metadata about a package/granule. It does not establish which renditions exist or
# whether the item embeds third-party copyrighted material (GovInfo policies), so SC redistributes metadata only.
GOVINFO_RIGHTS = {"license_label": "US Government work presumed (17 U.S.C. 105); third-party material not checked for this item",
                  "attribution": "U.S. Government Publishing Office, GovInfo; and the issuing agency",
                  "redistribution": "metadata-only", "terms_reference": "https://www.govinfo.gov/about/policies"}


class ProhibitedOperation(ValueError):
    """A request that could incur PACER fees or use a restricted endpoint."""


def assert_bound_endpoint(adapter_id: str, method: str, url: str) -> None:
    """Raise unless (method, url) is exactly the endpoint this adapter is bound to."""
    binding = BOUND_ENDPOINTS.get(adapter_id)
    if binding is None:
        raise ProhibitedOperation(f"adapter {adapter_id!r} has no bound endpoint")
    want_method, host, port, path, query_ok = binding
    try:
        parts = urlsplit(str(url))
        actual_port = parts.port or (443 if parts.scheme == "https" else None)
    except ValueError as exc:
        raise ProhibitedOperation("unparseable endpoint") from exc
    if (str(method).upper() != want_method or parts.scheme != "https" or parts.hostname != host
            or actual_port != port or parts.username or parts.password or parts.fragment
            or parts.path != path or (parts.query and not query_ok)):
        raise ProhibitedOperation(f"{adapter_id} may only send {want_method} https://{host}{path}")


def assert_courtlistener_path(url: str) -> None:
    """Exact CourtListener endpoints only (search, citation lookup); RECAP Fetch, uploads, prayers and every other
    resource are refused, as are other hosts, ports, schemes, API versions and path tricks."""
    for adapter_id in ("courtlistener_search_v4", "courtlistener_citation_lookup_v4"):
        method = BOUND_ENDPOINTS[adapter_id][0]
        try:
            assert_bound_endpoint(adapter_id, method, url)
            return
        except ProhibitedOperation:
            continue
    raise ProhibitedOperation("CourtListener endpoint is not permitted (exact search and citation-lookup endpoints only; "
                              "no PACER fetches, uploads or prayers)")


def _text(value: Any, limit: int = 2000) -> str:
    if isinstance(value, list):
        value = next((v for v in value if v), "")
    return " ".join(str(value or "").split())[:limit]


def _date(value: Any) -> str | None:
    match = re.match(r"^(\d{4})(-\d{2})?(-\d{2})?", str(value or ""))
    return "".join(g for g in match.groups() if g) if match else None


def _abs(path: Any) -> str:
    """A CourtListener page URL. Absolute URLs are kept only when they are https on www.courtlistener.com."""
    path = _text(path, 1000)
    if not path:
        return ""
    if "://" in path or path.startswith("//"):
        parts = urlsplit(path)
        return path if parts.scheme == "https" and parts.hostname == CL_HOST and not parts.port else ""
    return f"https://{CL_HOST}{path if path.startswith('/') else '/' + path}"


_RECAP_FILE = re.compile(r"^recap/[A-Za-z0-9._\-]+(?:/[A-Za-z0-9._\-]+)*\.pdf$")


def _free_archive_url(filepath_local: Any) -> str:
    """The free RECAP archive copy of a filing (storage.courtlistener.com/recap/...pdf), or '' when the provider path
    is not a plain archive path. Never a PACER/CM-ECF link."""
    path = _text(filepath_local, 1000).lstrip("/")
    if not _RECAP_FILE.fullmatch(path) or ".." in path:
        return ""
    url = f"https://{CL_STORAGE_HOST}/{path}"
    return "" if is_fee_bearing_url(url) else url


def _record(*, provider_id: str, record_class: RecordClass, title: str, identifiers: dict[str, str], issued: str | None,
            metadata: dict, access: dict, rights: dict, endpoint: str, retrieved_at: datetime, sha: str,
            contributors: list[dict] | None = None, subjects: list[str] | None = None,
            relationships: list[dict] | None = None) -> dict:
    identifiers = {k: str(v) for k, v in identifiers.items() if v not in (None, "", [])}
    payload = {
        "schema": "sc.core.research-source-record.v1",
        "record_id": make_record_id(provider_id, record_class, identifiers),
        "record_class": record_class.value, "provider_id": provider_id, "title": title[:2000] or "Untitled",
        "contributors": contributors or [], "issued": issued, "identifiers": identifiers,
        "metadata": {k: v for k, v in metadata.items() if v not in (None, "", [])},
        "subjects": (subjects or [])[:60], "access": {**access, "checked_at": retrieved_at},
        "rights": rights,
        "provenance": {"provider_id": provider_id, "executor": "core-live-data", "executor_version": EXECUTOR_VERSION,
                       "endpoint": endpoint, "retrieved_at": retrieved_at, "response_sha256": sha},
        "relationships": relationships or [],
    }
    return validate_record(payload).model_dump(mode="json", by_alias=True)


def _observation(record: dict, *, metric: str, record_type: str, authority: str, issuing_body: str, jurisdiction: str,
                 symbol: str, citation: str, published: datetime, retrieved_at: datetime, raw: dict) -> NormalizedObservation:
    return NormalizedObservation(
        source_record_id=record["record_id"], domain="legal_us", metric=metric, value_text=record["title"][:500],
        observed_at=published, published_at=published, freshness_status="official_record",
        quality_status="provider_metadata", methodology_url=record["rights"]["terms_reference"],
        dimensions={"record_class": record["record_class"], "access_state": record["access"]["state"],
                    "jurisdiction": jurisdiction, "official_symbol": symbol},
        metadata={"research_source_record": record, "source_record": raw},
        legal_record={
            "record_type": record_type, "authority_level": authority, "title": record["title"][:2000],
            "official_symbol": symbol[:500] or None, "issuing_body": issuing_body[:500] or None,
            "legal_body": issuing_body[:500] or None, "jurisdiction": jurisdiction, "legal_status": "official_record",
            "publication_date": published, "subjects": record.get("subjects") or [],
            "canonical_source_url": record["access"].get("url") or record["metadata"].get("record_url"),
            "citation": citation or None,
            "metadata": {"research_source_record_id": record["record_id"], "access_state": record["access"]["state"]},
        },
    )


def _reject(payload: Any, row: Any, exc: Exception) -> None:
    if isinstance(payload, dict):
        ident = row.get("cluster_id") or row.get("docket_id") or row.get("packageId") or row.get("id") if isinstance(row, dict) else None
        payload.setdefault("_sc_rejected", []).append({"id": str(ident or ""), "reason": str(exc)[:500]})


# Federal district/bankruptcy court ids are a state code + optional division letter + d (district) / b (bankruptcy).
# A bare state code + d/b is federal only for single-district states ("ind" is Indiana's state supreme court, not a
# district: Indiana's districts are innd/insd).
_SINGLE_DISTRICT = {"ak", "az", "co", "ct", "de", "dc", "hi", "id", "ks", "me", "md", "ma", "mn", "mt", "ne", "nv", "nh",
                    "nj", "nm", "nd", "or", "ri", "sc", "sd", "ut", "vt", "wy", "pr", "gu", "vi", "nmi"}
_STATES = _SINGLE_DISTRICT | {"al", "ar", "ca", "fl", "ga", "il", "in", "ia", "ky", "la", "mi", "ms", "mo", "ny", "nc",
                              "oh", "ok", "pa", "tn", "tx", "va", "wa", "wv", "wi"}
_FEDERAL_FIXED = re.compile(r"scotus|ca\d{1,2}|cadc|cafc|cit|uscfc|jpml|bap\d{1,2}|armfor|cavc|tax|cc|com|ccpa|cusc")


def _jurisdiction(court_id: str) -> str:
    cid = (court_id or "").lower()
    if not cid or cid == "unknown":
        return "us"
    if _FEDERAL_FIXED.fullmatch(cid):
        return "us-federal"
    m = re.fullmatch(r"([a-z]{2,3}?)([nsewmc]?)([db])", cid)
    if m and m.group(1) in _STATES and (m.group(2) or m.group(1) in _SINGLE_DISTRICT):
        return "us-federal"
    return "us-state"


class CourtListenerSearchAdapter(ConnectorAdapter):
    """Opinions (``type=o``) or RECAP dockets with their archived documents (``type=r``)."""
    adapter_id = "courtlistener_search_v4"

    def build_request(self, connector, parameters, settings) -> ConnectorRequest:
        query = str(self._required(parameters, "query")).strip()[:500]
        result_type = connector.configuration_json.get("result_type", "o")
        if result_type not in ("o", "r"):
            raise ValueError("result_type must be o (opinions) or r (RECAP dockets)")
        url = connector.base_url
        assert_bound_endpoint(self.adapter_id, "GET", url)
        if urlsplit(url).query:
            raise ProhibitedOperation("the connector base URL must not carry a query string")
        if not settings.courtlistener_api_token:
            raise ValueError("CourtListener token is not configured")
        params = {"q": query, "type": result_type, "order_by": parameters.get("order_by", "score desc")}
        for key in ("court", "filed_after", "filed_before"):
            if parameters.get(key):
                params[key] = str(parameters[key])[:100]
        return ConnectorRequest(method="GET", url=url, params=params, headers={
            "Authorization": f"Token {settings.courtlistener_api_token}", "Accept": "application/json",
            "User-Agent": settings.live_data_user_agent})

    def normalize(self, response, *, connector, parameters, retrieved_at):
        try:
            requested = str(response.request.url)
        except RuntimeError:
            requested = connector.base_url
        assert_courtlistener_path(requested)
        payload = response.json()
        sha = hashlib.sha256(response.content).hexdigest()
        endpoint = connector.base_url
        result_type = connector.configuration_json.get("result_type", "o")
        observations: list[NormalizedObservation] = []
        for row in payload.get("results") or []:
            if not isinstance(row, dict):
                continue
            try:
                observations.extend(self._opinion(row, endpoint, retrieved_at, sha) if result_type == "o"
                                    else self._docket(row, endpoint, retrieved_at, sha))
            except ValueError as exc:  # a hit that cannot form a conforming record is reported, never guessed
                _reject(payload, row, exc)
        return payload, observations

    def _opinion(self, row, endpoint, retrieved_at, sha):
        cluster = _text(row.get("cluster_id"), 40)
        if not cluster:
            return []
        court_id = _text(row.get("court_id"), 40)
        court = _text(row.get("court"), 300) or court_id
        cites = [c for c in (row.get("citation") or []) if isinstance(c, str) and c.strip()]
        case = _text(row.get("caseName") or row.get("caseNameFull"), 1000) or f"CourtListener cluster {cluster}"
        filed = _date(row.get("dateFiled"))
        url = _abs(row.get("absolute_url"))
        record = _record(
            provider_id="provider:courtlistener", record_class=RecordClass.judicial_opinion, title=case,
            identifiers={"courtlistener_cluster": cluster, "courtlistener_docket": _text(row.get("docket_id"), 40),
                         "reporter_citation": cites[0] if cites else ""},
            issued=filed,
            metadata={"court": court, "court_id": court_id, "docket_number": _text(row.get("docketNumber"), 200),
                      # A06: the provider's own court citation string (e.g. "D.D.C."), never derived from court_id.
                      "court_citation_string": _text(row.get("court_citation_string"), 80),
                      "citations": cites, "precedential_status": _text(row.get("status"), 80),
                      "judges": _text(row.get("judge"), 500), "record_url": url},
            access={"state": AccessState.full_text_public.value if url else AccessState.metadata_only.value,
                    "url": url or None, "basis": "CourtListener hosts opinion text at absolute_url"},
            rights=CL_RIGHTS, endpoint=endpoint, retrieved_at=retrieved_at, sha=sha,
            contributors=[{"role": "court", "literal": court}] if court else [],
            relationships=[{"relation": "decided-in", "target_class": "court", "target_identifier": court_id}] if court_id else [])
        published = parse_datetime(filed, default=retrieved_at) if filed else retrieved_at
        return [_observation(record, metric="us_judicial_opinion", record_type="us_judicial_opinion",
                             authority="judicial_decision", issuing_body=court, jurisdiction=_jurisdiction(court_id),
                             symbol=cites[0] if cites else _text(row.get("docketNumber"), 200),
                             citation=f"{case}, {cites[0]}" if cites else case, published=published,
                             retrieved_at=retrieved_at, raw=row)]

    def _docket(self, row, endpoint, retrieved_at, sha):
        docket_id = _text(row.get("docket_id"), 40)
        if not docket_id:
            return []
        court_id = _text(row.get("court_id"), 40)
        court = _text(row.get("court"), 300) or court_id
        number = _text(row.get("docketNumber"), 200) or f"docket {docket_id}"
        case = _text(row.get("caseName"), 1000) or f"CourtListener docket {docket_id}"
        filed = _date(row.get("dateFiled"))
        url = _abs(row.get("docket_absolute_url") or row.get("absolute_url"))
        published = parse_datetime(filed, default=retrieved_at) if filed else retrieved_at
        jurisdiction = _jurisdiction(court_id)
        docket = _record(
            provider_id="provider:courtlistener-recap", record_class=RecordClass.court_docket, title=case,
            identifiers={"courtlistener_docket": docket_id}, issued=filed,
            metadata={"court": court, "court_id": court_id, "docket_number": number, "record_url": url, "case_name": case,
                      "court_citation_string": _text(row.get("court_citation_string"), 80),
                      "assigned_to": _text(row.get("assignedTo"), 300), "cause": _text(row.get("cause"), 300)},
            access={"state": AccessState.metadata_only.value, "url": None, "basis": "Docket metadata from the RECAP archive"},
            rights=CL_RIGHTS, endpoint=endpoint, retrieved_at=retrieved_at, sha=sha,
            contributors=[{"role": "court", "literal": court}] if court else [])
        out = [_observation(docket, metric="us_court_docket", record_type="us_court_docket", authority="official_report",
                            issuing_body=court, jurisdiction=jurisdiction, symbol=number, citation=f"{case}, No. {number}",
                            published=published, retrieved_at=retrieved_at, raw={k: v for k, v in row.items() if k != "recap_documents"})]
        for doc in row.get("recap_documents") or []:
            if not isinstance(doc, dict) or not doc.get("id"):
                continue
            # A01: the free path is the RECAP archive copy only; anything else is "not in archive" and is never fetched.
            file_url = _free_archive_url(doc.get("filepath_local")) if doc.get("is_available") is True else ""
            available = bool(file_url)
            entry = _text(doc.get("entry_number") or doc.get("document_number"), 40)
            title = _text(doc.get("short_description") or doc.get("description"), 1000) or f"Docket entry {entry}"
            filing = _record(
                provider_id="provider:courtlistener-recap", record_class=RecordClass.court_filing, title=title,
                identifiers={"courtlistener_recap_document": _text(doc.get("id"), 40), "pacer_doc_id": _text(doc.get("pacer_doc_id"), 40),
                             "courtlistener_docket": docket_id},
                issued=_date(doc.get("entry_date_filed")) or filed,
                metadata={"court": court, "court_id": court_id, "docket_number": number, "entry_number": entry, "case_name": case,
                          "court_citation_string": _text(row.get("court_citation_string"), 80),
                          "document_type": _text(doc.get("document_type"), 40), "page_count": doc.get("page_count"),
                          "record_url": _abs(doc.get("absolute_url"))},
                access={"state": (AccessState.filing_available_free if available else AccessState.filing_not_in_archive).value,
                        "url": file_url or None,
                        "basis": "RECAP is_available + filepath_local; unavailable filings are not fetched from PACER"},
                rights=CL_RIGHTS, endpoint=endpoint, retrieved_at=retrieved_at, sha=sha,
                relationships=[{"relation": "filed-in", "target_class": "court-docket", "target_identifier": docket_id}])
            out.append(_observation(filing, metric="us_court_filing", record_type="us_court_filing", authority="official_report",
                                    issuing_body=court, jurisdiction=jurisdiction, symbol=f"{number} ECF {entry}".strip(),
                                    citation=f"{case}, No. {number}, ECF No. {entry}" if entry else f"{case}, No. {number}",
                                    published=published, retrieved_at=retrieved_at, raw=doc))
        return out


class CourtListenerCitationLookupAdapter(ConnectorAdapter):
    """Verifies reporter citations found in a text; each resolved cluster is recorded as an opinion."""
    adapter_id = "courtlistener_citation_lookup_v4"

    def build_request(self, connector, parameters, settings) -> ConnectorRequest:
        text = str(self._required(parameters, "text"))
        if len(text) > 64000:
            raise ValueError("Citation lookup text is limited to 64,000 characters")
        assert_bound_endpoint(self.adapter_id, "POST", connector.base_url)
        if not settings.courtlistener_api_token:
            raise ValueError("CourtListener token is not configured")
        return ConnectorRequest(method="POST", url=connector.base_url, data={"text": text}, headers={
            "Authorization": f"Token {settings.courtlistener_api_token}", "Accept": "application/json",
            "User-Agent": settings.live_data_user_agent})

    def normalize(self, response, *, connector, parameters, retrieved_at):
        payload = response.json()
        sha = hashlib.sha256(response.content).hexdigest()
        rows = payload if isinstance(payload, list) else []
        out = []
        search = CourtListenerSearchAdapter()
        for row in rows:
            if not isinstance(row, dict) or int(row.get("status") or 0) != 200:
                continue  # 404 = not found, 300 = ambiguous, 429 = over the per-request cap: never guessed
            for cluster in row.get("clusters") or []:
                if not isinstance(cluster, dict):
                    continue
                cites = []
                for c in cluster.get("citations") or []:
                    if isinstance(c, dict) and c.get("volume") and c.get("reporter") and c.get("page"):
                        cites.append(f"{c['volume']} {c['reporter']} {c['page']}")
                    elif isinstance(c, str):
                        cites.append(c)
                hit = {"cluster_id": cluster.get("id"), "docket_id": cluster.get("docket_id"),
                       "caseName": cluster.get("case_name") or cluster.get("caseName"),
                       "dateFiled": cluster.get("date_filed") or cluster.get("dateFiled"),
                       "court_id": cluster.get("court_id") or "", "court": cluster.get("court") or "",
                       "court_citation_string": cluster.get("court_citation_string") or "",
                       "citation": cites or [row.get("citation")], "absolute_url": cluster.get("absolute_url"),
                       "status": cluster.get("precedential_status")}
                if not hit["court_id"]:
                    hit["court_id"] = "unknown"
                    hit["court"] = hit["court"] or "Court not stated by provider"
                try:
                    out.extend(search._opinion(hit, connector.base_url, retrieved_at, sha))
                except ValueError as exc:
                    _reject(payload, cluster, exc)
        return payload, out


# GovInfo collection → (record class, authority level, record type)
GOVINFO_COLLECTIONS: dict[str, tuple[RecordClass, str, str]] = {
    "USCOURTS": (RecordClass.judicial_opinion, "judicial_decision", "us_judicial_opinion"),
    "BILLS": (RecordClass.legislation, "legislative_proposal", "us_bill"),
    "BILLSTATUS": (RecordClass.legislation, "legislative_proposal", "us_bill_status"),
    "PLAW": (RecordClass.legislation, "binding_statute", "us_public_law"),
    "STATUTE": (RecordClass.legislation, "binding_statute", "us_statutes_at_large"),
    "USCODE": (RecordClass.legislation, "binding_statute", "us_code"),
    "COMPS": (RecordClass.legislation, "binding_statute", "us_statute_compilation"),
    "CFR": (RecordClass.regulation, "binding_regulation", "us_cfr"),
    "ECFR": (RecordClass.regulation, "binding_regulation", "us_ecfr"),
    "FR": (RecordClass.regulation, "official_regulatory_publication", "us_federal_register"),
}


# A06: legal citation identifiers derived ONLY from GovInfo's documented package/granule id formats. An id that does
# not match a pattern yields no identifier and the record says its citation is incomplete (nothing is guessed).
_PLAW = re.compile(r"^PLAW-(\d{2,3})(publ|pvtl)(\d{1,4})$")
_BILL = re.compile(r"^BILLS-(\d{2,3})(hr|s|hjres|sjres|hconres|sconres|hres|sres)(\d{1,5})([a-z]{2,5})$")
_STATUTE_GRANULE = re.compile(r"^STATUTE-(\d{1,3})-Pg(\d{1,5})(?:-[A-Za-z0-9]+)*$")
_USC_GRANULE = re.compile(r"^USCODE-(\d{4})-title(\d{1,2}[A-Za-z]?)-(?:[A-Za-z0-9]+-)*sec([0-9]+[A-Za-z0-9]*(?:-[0-9A-Za-z]+)*)$")
_CFR_GRANULE = re.compile(r"^CFR-(\d{4})-title(\d{1,2})-vol\d{1,3}-sec(\d{1,4})-(\d{1,5}[A-Za-z]?)$")
_FR_DOC = re.compile(r"^(\d{4})-(\d{4,6})$")
_BILL_LABEL = {"hr": "H.R.", "s": "S.", "hjres": "H.J. Res.", "sjres": "S.J. Res.", "hconres": "H. Con. Res.",
               "sconres": "S. Con. Res.", "hres": "H. Res.", "sres": "S. Res."}


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def govinfo_legal_citation(collection: str, package: str, granule: str) -> dict[str, Any]:
    """``identifiers`` (dedup-safe, edition-specific where the publication is annual), ``legal_kind``,
    ``legal_citation`` (the citation core, e.g. ``Pub. L. No. 117-169``) and ``citation_status``/``citation_missing``."""
    code = collection.upper()
    if code == "PLAW" and (m := _PLAW.fullmatch(package)):
        congress, kind, number = int(m.group(1)), m.group(2), int(m.group(3))
        key = "public_law" if kind == "publ" else "private_law"
        label = "Pub. L. No." if kind == "publ" else "Priv. L. No."
        return {"identifiers": {key: f"{congress}-{number}"}, "legal_kind": "public-law" if kind == "publ" else "private-law",
                "legal_citation": f"{label} {congress}-{number}", "citation_status": "complete", "citation_missing": []}
    if code == "BILLS" and (m := _BILL.fullmatch(package)):
        congress, kind, number, version = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
        return {"identifiers": {"bill": f"{congress}-{kind}-{number}-{version}"}, "legal_kind": "bill",
                "legal_citation": f"{_BILL_LABEL[kind]} {number}, {_ordinal(congress)} Cong.", "bill_version": version,
                "citation_status": "complete", "citation_missing": []}
    if code == "STATUTE" and (m := _STATUTE_GRANULE.fullmatch(granule)):
        return {"identifiers": {"statutes_at_large": f"{int(m.group(1))}-{int(m.group(2))}"}, "legal_kind": "statute",
                "legal_citation": f"{int(m.group(1))} Stat. {int(m.group(2))}", "citation_status": "complete", "citation_missing": []}
    if code == "USCODE" and (m := _USC_GRANULE.fullmatch(granule)):
        year, title, section = m.group(1), m.group(2), m.group(3)
        return {"identifiers": {"usc_section": f"{title} USC {section} ({year} ed.)"}, "legal_kind": "usc",
                "legal_citation": f"{title} U.S.C. § {section}", "code_edition": year,
                "citation_status": "complete", "citation_missing": []}
    if code in ("CFR",) and (m := _CFR_GRANULE.fullmatch(granule)):
        year, title, part, sec = m.group(1), m.group(2), m.group(3), m.group(4)
        return {"identifiers": {"cfr_section": f"{title} CFR {part}.{sec} ({year})"}, "legal_kind": "cfr",
                "legal_citation": f"{title} C.F.R. § {part}.{sec}", "code_edition": year,
                "citation_status": "complete", "citation_missing": []}
    if code == "FR" and (m := _FR_DOC.fullmatch(granule)):
        # A Federal Register citation needs volume and first page, which a search hit does not carry.
        return {"identifiers": {"fr_doc_number": granule}, "legal_kind": "federal-register", "legal_citation": "",
                "citation_status": "incomplete", "citation_missing": ["federal-register-volume", "federal-register-page"]}
    kinds = {"PLAW": "public-law", "BILLS": "bill", "STATUTE": "statute", "USCODE": "usc", "CFR": "cfr", "ECFR": "cfr",
             "FR": "federal-register", "USCOURTS": "case"}
    if code in kinds:
        return {"identifiers": {}, "legal_kind": kinds[code], "legal_citation": "", "citation_status": "incomplete",
                "citation_missing": ["provider-identifier-not-recognised"]}
    return {"identifiers": {}, "legal_kind": "", "legal_citation": "", "citation_status": "not-applicable", "citation_missing": []}


class GovInfoSearchAdapter(ConnectorAdapter):
    adapter_id = "govinfo_search_v1"

    def build_request(self, connector, parameters, settings) -> ConnectorRequest:
        query = str(self._required(parameters, "query")).strip()[:1000]
        allowed = connector.configuration_json.get("allowed_collections") or sorted(set(GOVINFO_COLLECTIONS) | {"CREC", "CHRG", "GAOREPORTS", "CPD", "CRPT"})
        collections = [c for c in (parameters.get("collections") or []) if c in allowed]
        if collections:
            query = f"({query}) AND collection:({' OR '.join(collections)})"
        assert_bound_endpoint(self.adapter_id, "POST", connector.base_url)
        if not settings.govinfo_api_key:
            raise ValueError("GovInfo API key is not configured")
        page_size = min(max(int(parameters.get("limit", 20)), 1), 100)
        return ConnectorRequest(method="POST", url=connector.base_url, json_body={
            "query": query, "pageSize": page_size, "offsetMark": "*",
            "sorts": [{"field": "score", "sortOrder": "DESC"}], "resultLevel": "default"},
            headers={"X-Api-Key": settings.govinfo_api_key, "Accept": "application/json",
                     "User-Agent": settings.live_data_user_agent})  # key in a header, never in a stored URL

    def normalize(self, response, *, connector, parameters, retrieved_at):
        payload = response.json()
        sha = hashlib.sha256(response.content).hexdigest()
        out = []
        for row in payload.get("results") or []:
            if not isinstance(row, dict):
                continue
            package = _text(row.get("packageId"), 200)
            if not package:
                continue
            try:
                out.append(self._row(row, package, connector, retrieved_at, sha))
            except ValueError as exc:
                _reject(payload, row, exc)
        return payload, out

    def _row(self, row, package, connector, retrieved_at, sha):
            granule = _text(row.get("granuleId"), 300)
            code = _text(row.get("collectionCode"), 40).upper() or package.split("-", 1)[0].upper()
            record_class, authority, record_type = GOVINFO_COLLECTIONS.get(
                code, (RecordClass.official_document, "official_report", f"us_{code.lower() or 'document'}"))
            title = _text(row.get("title"), 2000) or package
            issued = _date(row.get("dateIssued"))
            authors = [a for a in (row.get("governmentAuthor") or []) if isinstance(a, str) and a.strip()]
            body = authors[0] if authors else "U.S. Government Publishing Office"
            details = f"https://www.govinfo.gov/app/details/{package}" + (f"/{granule}" if granule else "")
            legal = govinfo_legal_citation(code, package, granule)
            metadata = {"collection": code, "issuing_body": body, "government_authors": authors[:10], "record_url": details,
                        "details_page_url": details, "renditions": "not-verified",
                        "result_level": "granule" if granule else "package",
                        "third_party_rights": "not-checked", "last_modified": _text(row.get("lastModified"), 40),
                        "legal_kind": legal["legal_kind"], "legal_citation": legal["legal_citation"],
                        "citation_status": legal["citation_status"], "citation_missing": legal["citation_missing"],
                        "code_edition": legal.get("code_edition"), "bill_version": legal.get("bill_version")}
            if record_class == RecordClass.judicial_opinion:
                metadata["court"] = body
            record = _record(
                provider_id="provider:govinfo", record_class=record_class, title=title,
                identifiers={"govinfo_package": package, "govinfo_granule": granule, **legal["identifiers"]},
                issued=issued, metadata=metadata,
                # A05: a search hit proves a details page exists, not which renditions are available or their rights.
                access={"state": AccessState.metadata_only.value, "url": None,
                        "basis": "GovInfo search hit: details page only; renditions and third-party rights not verified"},
                rights=GOVINFO_RIGHTS, endpoint=connector.base_url, retrieved_at=retrieved_at, sha=sha,
                contributors=[{"role": "issuing-body", "literal": a} for a in authors[:10]])
            published = parse_datetime(issued, default=retrieved_at) if issued else retrieved_at
            symbol = legal["legal_citation"] or granule or package
            return _observation(record, metric="us_official_document", record_type=record_type, authority=authority,
                                issuing_body=body, jurisdiction="us-federal", symbol=symbol,
                                citation=(f"{title}, {legal['legal_citation']}" if legal["legal_citation"] else f"{title} ({package})"),
                                published=published, retrieved_at=retrieved_at, raw=row)


# A03: CourtListener's citation lookup has its own content-level throttle (citations, not requests). The pre-dispatch
# count is deliberately generous (it over-counts rather than under-counts) so a request cannot exceed the cap.
_CANDIDATE_CITATION = re.compile(r"\b\d{1,4}\s+[A-Z][A-Za-z0-9.'&]*(?:\s+[A-Za-z0-9.'&]+){0,4}?\s+\d{1,5}\b")


def candidate_citation_count(text: str) -> int:
    return len(_CANDIDATE_CITATION.findall(text or ""))


US_LEGAL_ADAPTERS: dict[str, ConnectorAdapter] = {
    CourtListenerSearchAdapter.adapter_id: CourtListenerSearchAdapter(),
    CourtListenerCitationLookupAdapter.adapter_id: CourtListenerCitationLookupAdapter(),
    GovInfoSearchAdapter.adapter_id: GovInfoSearchAdapter(),
}

# Authority levels added for US domestic law (the existing taxonomy is international-law oriented).
US_LEGAL_AUTHORITY_TAXONOMY = {
    "binding_statute": "Enacted US federal statute (public law, Statutes at Large or US Code).",
    "legislative_proposal": "Bill or bill status; not law unless enacted.",
    "binding_regulation": "Codified federal regulation (CFR/eCFR).",
    "official_regulatory_publication": "Federal Register document (rule, proposed rule, notice); legal effect depends on type.",
}
