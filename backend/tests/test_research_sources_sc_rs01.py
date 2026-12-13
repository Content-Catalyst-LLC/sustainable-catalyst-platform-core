"""SC-RESEARCH-SOURCES-01: shared research-source framework, CourtListener/RECAP/GovInfo adapters, PACER guard,
request budgets, flag gating. Offline: synthetic fixtures shaped like the documented v4 / GovInfo responses."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

import httpx
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.connectors.adapters import ADAPTERS
from app.connectors.us_legal import ProhibitedOperation, assert_courtlistener_path
from app.main import create_app
from app.models import LiveDataConnector
from app.services.live_data import LiveDataRuntime
from app.services.research_sources import (
    AccessState,
    RecordClass,
    conformance_report,
    dedup_key,
    framework_document,
    make_record_id,
    research_source_providers,
    validate_record,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)

CL_OPINIONS = {"count": 2, "next": None, "results": [
    {"cluster_id": 2812209, "docket_id": 4214664, "caseName": "Obergefell v. Hodges", "court": "Supreme Court of the United States",
     "court_id": "scotus", "dateFiled": "2015-06-26", "docketNumber": "14-556", "citation": ["576 U.S. 644", "135 S. Ct. 2584"],
     "absolute_url": "/opinion/2812209/obergefell-v-hodges/", "status": "Published", "judge": "Kennedy",
     "opinions": [{"id": 3070000, "snippet": "..."}]},
    {"cluster_id": 999, "docket_id": 1, "caseName": "State v. Example", "court": "Supreme Court of Ohio", "court_id": "ohio",
     "dateFiled": "2019-01-02", "docketNumber": "2018-0001", "citation": [], "absolute_url": "/opinion/999/state-v-example/"},
]}
CL_RECAP = {"count": 1, "results": [
    {"docket_id": 68571705, "caseName": "Example Corp. v. Agency", "court": "District Court, D. Columbia", "court_id": "dcd",
     "docketNumber": "1:23-cv-01234", "dateFiled": "2023-05-01", "docket_absolute_url": "/docket/68571705/example-corp-v-agency/",
     "assignedTo": "Judge A", "cause": "05:702 Administrative Procedure Act",
     "recap_documents": [
         {"id": 111, "entry_number": 1, "short_description": "Complaint", "is_available": True,
          "filepath_local": "recap/gov.uscourts.dcd.1234/gov.uscourts.dcd.1234.1.0.pdf", "pacer_doc_id": "04501234567",
          "absolute_url": "/docket/68571705/1/example-corp-v-agency/", "page_count": 30, "entry_date_filed": "2023-05-01"},
         {"id": 112, "entry_number": 2, "short_description": "Exhibit", "is_available": False, "filepath_local": "",
          "pacer_doc_id": "04501234568", "absolute_url": "/docket/68571705/2/example-corp-v-agency/"}]}]}
GOVINFO = {"count": 3, "offsetMark": "x", "results": [
    {"title": "Public Law 117 - 169 - Inflation Reduction Act of 2022", "packageId": "PLAW-117publ169", "collectionCode": "PLAW",
     "dateIssued": "2022-08-16", "governmentAuthor": ["Congress"], "lastModified": "2022-11-01T00:00:00Z"},
    {"title": "40 CFR 50.1 - Definitions", "packageId": "CFR-2023-title40-vol2", "granuleId": "CFR-2023-title40-vol2-sec50-1",
     "collectionCode": "CFR", "dateIssued": "2023-07-01", "governmentAuthor": ["Environmental Protection Agency"]},
    {"title": "Congressional Record", "packageId": "CREC-2024-01-10", "collectionCode": "CREC", "dateIssued": "2024-01-10"},
]}


def make_client(tmp_path, monkeypatch, *, enabled=True, token="cl-test-token", govkey="gov-test-key",
                providers=("courtlistener", "govinfo"), operator_key="op-secret", service_key="svc-secret"):
    for name, on in (("SC_CORE_RESEARCH_SOURCES_ENABLED", enabled),
                     ("SC_CORE_RESEARCH_SOURCES_COURTLISTENER", enabled and "courtlistener" in providers),
                     ("SC_CORE_RESEARCH_SOURCES_GOVINFO", enabled and "govinfo" in providers)):
        if on:
            monkeypatch.setenv(name, "true")
        else:
            monkeypatch.delenv(name, raising=False)
    settings = Settings(environment="test", database_url=f"sqlite:///{tmp_path / 'rs.db'}", write_api_key="test-secret",
                        public_reads=True, cors_origins=("http://testserver",), max_graph_depth=3, page_size_max=200,
                        scientific_object_storage_root=str(tmp_path / "so"), research_sources_enabled=enabled,
                        courtlistener_api_token=token, govinfo_api_key=govkey,
                        research_sources_operator_key=operator_key, research_sources_service_key=service_key,
                        research_sources_courtlistener=enabled and "courtlistener" in providers,
                        research_sources_govinfo=enabled and "govinfo" in providers)
    return TestClient(create_app(settings))


W = {"X-SC-API-Key": "test-secret", "X-SC-Operator-Key": "op-secret"}  # write key + research operator key (A02)
S = {"X-SC-Service-Key": "svc-secret"}  # research-source service routes (A02)


def stored(client, record_class=None):
    """Records as persisted (bypassing the serving boundary), for checking what the adapters produced."""
    from app.models import LiveDataObservation
    with client.app.state.database.session_factory() as db:
        rows = db.query(LiveDataObservation).filter(LiveDataObservation.domain == "legal_us").all()
        out = [r.metadata_json["research_source_record"] for r in rows]
    return [r for r in out if record_class is None or r["record_class"] == record_class]


def enable(client, *ids, review_courtlistener=True):
    from app.models import LiveDataSource
    with client.app.state.database.session_factory() as db:
        for cid in ids:
            row = db.get(LiveDataConnector, cid)
            row.enabled, row.status = True, "active"
        if review_courtlistener:
            db.get(LiveDataSource, "courtlistener").review_status = "APPROVED_WITH_ATTRIBUTION"
        db.commit()


def mock(client, handler, seen=None):
    async def wrapped(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)
    client.app.state.live_data_runtime = LiveDataRuntime(client.app.state.settings, transport=httpx.MockTransport(wrapped))


# --- framework / contract -------------------------------------------------------------------------------------

def test_framework_registers_four_providers_on_the_unchanged_registry_contract():
    providers = {p.registry_record.provider_id: p for p in research_source_providers()}
    assert set(providers) == {"provider:openlibrary", "provider:courtlistener", "provider:courtlistener-recap", "provider:govinfo"}
    assert providers["provider:openlibrary"].executor == "library-backend"
    assert {providers[k].executor for k in ("provider:courtlistener", "provider:courtlistener-recap", "provider:govinfo")} == {"core-live-data"}
    assert "recap-fetch" in providers["provider:courtlistener-recap"].prohibited_operations
    assert providers["provider:courtlistener"].rate_policy.per_day == 125
    assert providers["provider:courtlistener"].terms_verified is False  # terms page unreadable: owner must review
    doc = framework_document(True)
    assert doc["boundaries"]["pacer_fees_may_be_incurred"] is False
    assert doc["boundaries"]["metadata_implies_full_text"] is False


def _record(**over):
    ids = over.pop("identifiers", {"courtlistener_cluster": "1"})
    rc = over.pop("record_class", "judicial-opinion")
    base = {"schema": "sc.core.research-source-record.v1", "record_id": make_record_id("provider:courtlistener", rc, ids),
            "record_class": rc, "provider_id": "provider:courtlistener", "title": "A v. B", "identifiers": ids,
            "metadata": {"court": "scotus"},
            "access": {"state": "metadata-only", "checked_at": NOW.isoformat(), "basis": "fixture"},
            "rights": {"license_label": "x", "attribution": "y", "redistribution": "unknown", "terms_reference": "ref"},
            "provenance": {"provider_id": "provider:courtlistener", "executor": "core-live-data", "executor_version": "t",
                           "endpoint": "https://www.courtlistener.com/api/rest/v4/search/", "retrieved_at": NOW.isoformat(),
                           "response_sha256": "0" * 64}}
    base.update(over)
    return base


def test_record_contract_separates_metadata_from_access_and_refuses_pacer_links():
    assert validate_record(_record()).access.state == AccessState.metadata_only
    with pytest.raises(ValueError, match="requires an https url"):
        validate_record(_record(access={"state": "full-text-public", "checked_at": NOW.isoformat(), "basis": "fixture"}))
    with pytest.raises(ValueError, match="prohibited"):
        validate_record(_record(access={"state": "filing-available-free", "url": "https://ecf.dcd.uscourts.gov/doc1/1",
                                        "checked_at": NOW.isoformat(), "basis": "fixture"}))
    with pytest.raises(ValueError, match="carries no url"):
        validate_record(_record(access={"state": "filing-not-in-archive", "url": "https://storage.courtlistener.com/x.pdf",
                                        "checked_at": NOW.isoformat(), "basis": "fixture"}))
    with pytest.raises(ValueError, match="prohibited"):
        validate_record(_record(metadata={"court": "x", "link": "https://pacer.uscourts.gov/x"}))
    with pytest.raises(ValueError, match="requires metadata: court"):
        validate_record(_record(metadata={}))
    with pytest.raises(ValueError, match="deterministic id"):
        validate_record(_record(record_id="rsr:" + "1" * 40))
    bad = _record()
    bad["provenance"]["endpoint"] = "https://api.govinfo.gov/search?api_key=SECRET"
    with pytest.raises(ValueError, match="credentials"):
        validate_record(bad)


def test_dedup_key_precedence_and_conformance_report_flags_duplicates():
    assert dedup_key("bibliographic-edition", {"openlibrary_edition": "OL1M", "isbn13": "9780140328721"}) == \
        "bibliographic-edition|isbn13|9780140328721"
    report = conformance_report([_record(), _record(), {"schema": "nope"}])
    assert report["conforming"] == 2
    assert report["duplicates"][0]["duplicate_of"] == 0
    assert report["results"][2]["ok"] is False


# --- PACER guard ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["recap-fetch/", "prayers/", "recap-query/", "recap/", "recap-email/", "anything-else/"])
def test_courtlistener_fee_bearing_or_unlisted_endpoints_are_refused(path):
    with pytest.raises(ProhibitedOperation):
        assert_courtlistener_path("https://www.courtlistener.com/api/rest/v4/" + path)


def test_courtlistener_allowed_read_paths_and_host_pinning():
    assert_courtlistener_path("https://www.courtlistener.com/api/rest/v4/search/")
    assert_courtlistener_path("https://www.courtlistener.com/api/rest/v4/citation-lookup/")
    for url in ("http://www.courtlistener.com/api/rest/v4/search/", "https://evil.example/api/rest/v4/search/",
                "https://www.courtlistener.com/api/rest/v3/search/"):
        with pytest.raises(ProhibitedOperation):
            assert_courtlistener_path(url)


@pytest.mark.parametrize("court,expected", [("scotus", "us-federal"), ("ca9", "us-federal"), ("cadc", "us-federal"),
                                            ("nysd", "us-federal"), ("dcd", "us-federal"), ("mdd", "us-federal"),
                                            ("innd", "us-federal"), ("nysb", "us-federal"), ("ind", "us-state"),
                                            ("md", "us-state"), ("cal", "us-state"), ("ohio", "us-state"), ("", "us")])
def test_jurisdiction_classification(court, expected):
    from app.connectors.us_legal import _jurisdiction
    assert _jurisdiction(court) == expected


def test_no_adapter_source_mentions_a_pacer_purchase_route():
    import inspect
    import app.connectors.us_legal as module
    source = inspect.getsource(module)
    for cls in (module.CourtListenerSearchAdapter, module.CourtListenerCitationLookupAdapter):
        assert "recap-fetch" not in inspect.getsource(cls)
    assert "pacer.uscourts.gov" not in source


# --- flag gating ---------------------------------------------------------------------------------------------

def test_flag_off_seeds_nothing_and_hides_the_api(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, enabled=False) as client:
        ids = {x["id"] for x in client.get("/v1/live/connectors").json()}
        assert not any(i.startswith(("courtlistener.", "govinfo.")) for i in ids)
        assert len(ids) == 39  # unchanged catalogue
        assert client.get("/v1/research-sources/framework").status_code == 404
        assert client.get("/v1/research-sources/records").status_code == 404
    assert {"courtlistener_search_v4", "govinfo_search_v1"} <= set(ADAPTERS)


def test_flag_on_seeds_connectors_disabled_with_credential_and_terms_gates(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, token="", govkey="") as client:
        connectors = {x["id"]: x for x in client.get("/v1/live/connectors?enabled=false").json()}
        for cid in ("courtlistener.opinions-search", "courtlistener.recap-search", "courtlistener.citation-lookup", "govinfo.search"):
            assert connectors[cid]["enabled"] is False
        health = {x["id"]: x["configuration_status"] for x in client.get("/v1/live/connectors/health").json()["connectors"]}
        assert health["courtlistener.opinions-search"] == "credential_required"
        assert health["govinfo.search"] == "credential_required"
        fw = client.get("/v1/research-sources/framework", headers=S)
        assert fw.status_code == 200 and fw.headers["x-robots-tag"].startswith("noindex")
    (tmp_path / "b").mkdir()
    with make_client(tmp_path / "b", monkeypatch) as client:
        enable(client, "courtlistener.opinions-search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=CL_OPINIONS))
        refused = client.post("/v1/live/connectors/courtlistener.opinions-search/ingest", headers=W,
                              json={"parameters": {"query": "marriage"}, "requested_by": "pytest"})
        assert refused.status_code == 403  # PENDING_TERMS_REVIEW fails the strict free-source gate


# --- CourtListener ingestion ---------------------------------------------------------------------------------

def test_courtlistener_opinions_ingest_into_legal_records_with_conforming_source_records(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search")
        mock(client, lambda r: httpx.Response(200, json=CL_OPINIONS), seen)
        run = client.post("/v1/live/connectors/courtlistener.opinions-search/ingest", headers=W,
                          json={"parameters": {"query": "same-sex marriage", "court": "scotus"}, "requested_by": "pytest"})
        assert run.status_code == 200, run.text
        assert run.json()["details"]["international_law_records_created"] == 2
        req = seen[0]
        assert req.url.host == "www.courtlistener.com" and req.url.path == "/api/rest/v4/search/"
        assert req.headers["authorization"] == "Token cl-test-token"
        assert req.url.params["type"] == "o"
        assert "cl-test-token" not in str(run.json())  # redacted from stored parameters/details

        found = client.get("/v1/research-sources/records?q=Obergefell", headers=S).json()
        # A02/A05: CourtListener terms await the owner's review, so its records are persisted but never served.
        assert found["provider_called"] is False and found["total"] == 0
        assert found["withheld"] == {"provider-terms-pending-owner-review": 1}
        record = validate_record([r for r in stored(client) if r["title"] == "Obergefell v. Hodges"][0])
        assert record.record_class == RecordClass.judicial_opinion
        assert record.identifiers["reporter_citation"] == "576 U.S. 644"
        assert record.access.state == AccessState.full_text_public
        assert record.access.url == "https://www.courtlistener.com/opinion/2812209/obergefell-v-hodges/"
        assert record.provenance.executor == "core-live-data" and len(record.provenance.response_sha256) == 64

        assert client.get(f"/v1/research-sources/records/{record.record_id}", headers=S).status_code == 404
        assert client.get("/v1/research-sources/records/rsr:" + "0" * 40, headers=S).status_code == 404

        # A02: research-source legal records are not reachable through the generic international-law routes.
        assert client.get("/v1/international-law/records?limit=10").json()["items"] == []
        from app.models import InternationalLawRecord
        with client.app.state.database.session_factory() as db:
            by_title = {x.title: {"jurisdiction": x.jurisdiction, "authority_level": x.authority_level, "public": x.public}
                        for x in db.query(InternationalLawRecord).all()}
        assert not any(x["public"] for x in by_title.values())
        assert by_title["Obergefell v. Hodges"]["jurisdiction"] == "us-federal"
        assert by_title["Obergefell v. Hodges"]["authority_level"] == "judicial_decision"
        assert by_title["State v. Example"]["jurisdiction"] == "us-state"


def test_recap_dockets_mark_archive_filings_free_and_never_link_pacer_for_missing_ones(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json=CL_RECAP))
        assert client.post("/v1/live/connectors/courtlistener.recap-search/ingest", headers=W,
                           json={"parameters": {"query": "Administrative Procedure Act"}}).status_code == 200
        items = stored(client)
        by_class = {}
        for item in items:
            by_class.setdefault(item["record_class"], []).append(item)
        assert len(by_class["court-docket"]) == 1 and by_class["court-docket"][0]["access"]["state"] == "metadata-only"
        filings = {f["metadata"]["entry_number"]: f for f in by_class["court-filing"]}
        assert filings["1"]["access"]["state"] == "filing-available-free"
        assert filings["1"]["access"]["url"].startswith("https://storage.courtlistener.com/recap/")
        assert filings["2"]["access"]["state"] == "filing-not-in-archive"
        assert filings["2"]["access"].get("url") is None
        assert filings["2"]["identifiers"]["pacer_doc_id"] == "04501234568"


def test_shared_courtlistener_budget_refuses_the_sixth_request_in_a_minute(tmp_path, monkeypatch):
    calls = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search", "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json={"results": []}), calls)
        statuses = []
        for i in range(6):
            cid = "courtlistener.opinions-search" if i % 2 == 0 else "courtlistener.recap-search"
            statuses.append(client.post(f"/v1/live/connectors/{cid}/ingest", headers=W,
                                        json={"parameters": {"query": f"q{i}"}}).status_code)
        assert statuses == [200] * 5 + [429]
        assert len(calls) == 5  # the refused run never reached the provider


def test_citation_lookup_records_only_resolved_citations(tmp_path, monkeypatch):
    payload = [
        {"citation": "576 U.S. 644", "status": 200, "clusters": [{"id": 2812209, "docket_id": 4214664, "case_name": "Obergefell v. Hodges",
          "date_filed": "2015-06-26", "court_id": "scotus", "court": "Supreme Court of the United States",
          "citations": [{"volume": 576, "reporter": "U.S.", "page": "644"}], "absolute_url": "/opinion/2812209/obergefell-v-hodges/"}]},
        {"citation": "1 U.S. 999999", "status": 404, "clusters": []},
        {"citation": "2 F. 3", "status": 300, "clusters": [{"id": 1}, {"id": 2}]},
    ]
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.citation-lookup")
        seen = []
        mock(client, lambda r: httpx.Response(200, json=payload), seen)
        run = client.post("/v1/live/connectors/courtlistener.citation-lookup/ingest", headers=W,
                          json={"parameters": {"text": "See 576 U.S. 644; 1 U.S. 999999; 2 F. 3."}})
        assert run.status_code == 200, run.text
        assert seen[0].method == "POST" and seen[0].url.path == "/api/rest/v4/citation-lookup/"
        assert run.json()["records_created"] == 1  # 404 and ambiguous 300 are never guessed


# --- GovInfo -------------------------------------------------------------------------------------------------

def test_govinfo_search_classifies_collections_and_keeps_the_key_out_of_urls(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO), seen)
        run = client.post("/v1/live/connectors/govinfo.search/ingest", headers=W,
                          json={"parameters": {"query": "clean air", "collections": ["PLAW", "CFR", "NOPE"]}})
        assert run.status_code == 200, run.text
        req = seen[0]
        assert req.method == "POST" and "api_key" not in str(req.url) and req.headers["x-api-key"] == "gov-test-key"
        assert b"collection:(PLAW OR CFR)" in req.content
        items = {x["identifiers"]["govinfo_package"]: x for x in client.get("/v1/research-sources/records?limit=10", headers=S).json()["items"]}
        assert items["PLAW-117publ169"]["record_class"] == "legislation"
        assert items["CFR-2023-title40-vol2"]["record_class"] == "regulation"
        # A05: a search hit is a details page, not verified full text.
        assert items["CFR-2023-title40-vol2"]["access"] == {**items["CFR-2023-title40-vol2"]["access"], "state": "metadata-only", "url": None}
        assert items["CFR-2023-title40-vol2"]["metadata"]["details_page_url"] == \
            "https://www.govinfo.gov/app/details/CFR-2023-title40-vol2/CFR-2023-title40-vol2-sec50-1"
        assert items["CREC-2024-01-10"]["record_class"] == "official-document"
        for item in items.values():
            assert "gov-test-key" not in str(item)
        only_regs = client.get("/v1/research-sources/records?record_class=regulation", headers=S).json()
        assert only_regs["total"] == 1


def test_malformed_provider_rows_are_reported_not_guessed(tmp_path, monkeypatch):
    bad = copy.deepcopy(CL_RECAP)
    bad["results"][0]["court"] = ""
    bad["results"][0]["court_id"] = ""
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json=bad))
        run = client.post("/v1/live/connectors/courtlistener.recap-search/ingest", headers=W, json={"parameters": {"query": "x"}})
        assert run.status_code == 200
        assert run.json()["records_received"] == 0


def test_each_provider_has_its_own_flag(tmp_path, monkeypatch):
    """GovInfo can go live without CourtListener (and vice versa): catalog seeding and ingestion follow per-provider flags."""
    client = make_client(tmp_path, monkeypatch, providers=("govinfo",))
    with client:
        ids = {c["id"] for c in client.get("/v1/live/connectors?enabled=false").json()}
        assert "govinfo.search" in ids and not any(i.startswith("courtlistener.") for i in ids)
        from app.models import LiveDataConnector
        from app.services.live_data import LiveDataRuntime
        svc = LiveDataRuntime(client.app.state.settings)
        assert svc.connector_configuration_status(LiveDataConnector(id="x", source_id="x", name="x", adapter="courtlistener_search_v4")) == "subsystem_disabled"
        assert svc.connector_configuration_status(LiveDataConnector(id="y", source_id="y", name="y", adapter="govinfo_search_v1")) != "subsystem_disabled"


def test_budget_check_and_run_insert_take_a_postgres_advisory_lock_per_group():
    """Scheduler and worker are separate processes: the check-and-record step must serialize in the database."""
    import types
    from app.services.live_data import _budget_lock
    calls = []

    class FakeDB:
        def get_bind(self):
            return types.SimpleNamespace(dialect=types.SimpleNamespace(name="postgresql"))
        def execute(self, stmt, params):
            calls.append((str(stmt), params))
        def rollback(self):
            calls.append(("rollback", None))

    def conn(cid, group, adapter="courtlistener_search_v4"):
        return types.SimpleNamespace(id=cid, adapter=adapter,
                                     configuration_json={"request_budget": {"per_day": 125, "shared_budget_group": group}})

    with _budget_lock(FakeDB(), conn("courtlistener.opinions-search", "courtlistener-account")):
        pass
    with _budget_lock(FakeDB(), conn("courtlistener.citation-lookup", "renamed-group", "courtlistener_citation_lookup_v4")):
        pass  # A03: the account group is fixed in code; a renamed configured group cannot split the account
    assert [c[0] for c in calls] == ["SELECT pg_advisory_xact_lock(:key)"] * 2
    assert calls[0][1] == calls[1][1]  # one lock per provider account, not per connector
    with pytest.raises(RuntimeError):
        with _budget_lock(FakeDB(), conn("govinfo.search", "govinfo-key", "govinfo_search_v1")):
            raise RuntimeError("budget reached")
    assert calls[-1] == ("rollback", None) and calls[-2][1] != calls[0][1]
    no_budget = types.SimpleNamespace(id="x", adapter="fred_series_v1", configuration_json={})
    with _budget_lock(FakeDB(), no_budget):
        pass
    assert len(calls) == 4  # connectors without a budget take no lock


# (A01) The former source-text redirect check was replaced by behavioural tests with a mocked transport in
# tests/test_research_sources_remediation_sc_rs01.py.
