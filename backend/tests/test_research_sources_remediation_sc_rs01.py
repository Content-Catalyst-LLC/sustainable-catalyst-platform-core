"""SC-RESEARCH-SOURCES-01 — remediation of Codex Phase A findings A01–A06 (Core side). Offline only: synthetic,
provider-shaped fixtures through httpx.MockTransport. No provider is contacted and no credential is real."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from app.connectors.us_legal import (
    ProhibitedOperation,
    assert_bound_endpoint,
    candidate_citation_count,
    govinfo_legal_citation,
)
from app.models import InternationalLawRecord, LiveDataConnector, LiveDataIngestionRun, LiveDataObservation, LiveDataRawRecord
from app.services import live_data
from app.services.live_data import LiveDataRuntime, LiveDataRuntimeError, effective_budget
from app.services.research_sources import validate_record

from tests.test_research_sources_sc_rs01 import CL_RECAP, GOVINFO, S, W, enable, make_client, mock, stored

BACKEND = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def ingest(client, cid, params, headers=W):
    return client.post(f"/v1/live/connectors/{cid}/ingest", headers=headers, json={"parameters": params, "requested_by": "pytest"})


def runs(client, cid=None):
    with client.app.state.database.session_factory() as db:
        q = db.query(LiveDataIngestionRun)
        if cid:
            q = q.filter(LiveDataIngestionRun.connector_id == cid)
        return [(r.status, dict(r.details_json or {}), dict(r.parameters_json or {}), r.error_message) for r in q.all()]


# =============================================================================================================
# A01 — exact endpoint binding; a redirect cannot dispatch a second request; free archive vs unavailable filing

@pytest.mark.parametrize("adapter,method,url", [
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com:443/api/rest/v4/search/?q=x&type=o"),
    ("courtlistener_citation_lookup_v4", "POST", "https://www.courtlistener.com/api/rest/v4/citation-lookup/"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov/search"),
])
def test_bound_endpoint_accepts_exactly_the_bound_endpoint(adapter, method, url):
    assert_bound_endpoint(adapter, method, url)


@pytest.mark.parametrize("adapter,method,url", [
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/search/../recap-fetch/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/search/extra/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/search"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/recap-fetch/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/dockets/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/citation-lookup/"),
    ("courtlistener_search_v4", "POST", "https://www.courtlistener.com/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com:8443/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "http://www.courtlistener.com/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://user:pw@www.courtlistener.com/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://courtlistener.com/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com.evil.example/api/rest/v4/search/"),
    ("courtlistener_search_v4", "GET", "https://www.courtlistener.com/api/rest/v4/search/#frag"),
    ("courtlistener_search_v4", "GET", "https://ecf.dcd.uscourts.gov/cgi-bin/DktRpt.pl"),
    ("courtlistener_citation_lookup_v4", "GET", "https://www.courtlistener.com/api/rest/v4/citation-lookup/"),
    ("courtlistener_citation_lookup_v4", "POST", "https://www.courtlistener.com/api/rest/v4/citation-lookup/?x=1"),
    ("courtlistener_citation_lookup_v4", "POST", "https://www.courtlistener.com/api/rest/v4/recap-fetch/"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov/search/"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov/packages/PLAW-117publ169/summary"),
    ("govinfo_search_v1", "GET", "https://api.govinfo.gov/search"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov:444/search"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov.evil.example/search"),
    ("govinfo_search_v1", "POST", "https://api.govinfo.gov/search?api_key=x"),
    ("unknown_adapter", "GET", "https://www.courtlistener.com/api/rest/v4/search/"),
])
def test_bound_endpoint_refuses_any_other_origin_port_method_or_route(adapter, method, url):
    with pytest.raises(ProhibitedOperation):
        assert_bound_endpoint(adapter, method, url)


@pytest.mark.parametrize("cid,params,location", [
    ("courtlistener.opinions-search", {"query": "x"}, "https://www.courtlistener.com/api/rest/v4/recap-fetch/"),
    ("courtlistener.recap-search", {"query": "x"}, "https://ecf.dcd.uscourts.gov/doc1/045012345678"),
    ("courtlistener.citation-lookup", {"text": "576 U.S. 644"}, "https://pacer.uscourts.gov/"),
    ("govinfo.search", {"query": "x"}, "https://evil.example/search"),
])
def test_a_redirect_response_never_dispatches_a_second_request(tmp_path, monkeypatch, cid, params, location):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, cid)
        mock(client, lambda r: httpx.Response(302, headers={"location": location}), seen)
        response = ingest(client, cid, params)
        assert response.status_code == 502 and "302" in response.json()["detail"]
        assert len(seen) == 1  # exactly one request reached the transport
        assert stored(client) == []
        status, details, _, _ = runs(client, cid)[0]
        assert status == "failed" and len(details["dispatches"]) == 1


def test_even_if_redirect_following_were_enabled_the_dispatch_binding_stops_the_second_request(tmp_path, monkeypatch):
    """Defence in depth: force follow_redirects=True on the client; the per-dispatch binding still refuses the hop."""
    original = httpx.AsyncClient.__init__

    def forced(self, *args, **kwargs):
        kwargs["follow_redirects"] = True
        original(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", forced)
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(302, headers={"location": "https://www.courtlistener.com/api/rest/v4/recap-fetch/"}), seen)
        response = ingest(client, "courtlistener.recap-search", {"query": "x"})
        assert response.status_code == 422 and "may only send" in response.json()["detail"]
        assert [str(r.url).split("?")[0] for r in seen] == ["https://www.courtlistener.com/api/rest/v4/search/"]


def test_an_edited_connector_url_is_refused_before_dispatch_and_does_not_consume_budget(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search")
        with client.app.state.database.session_factory() as db:
            db.get(LiveDataConnector, "courtlistener.opinions-search").base_url = "https://www.courtlistener.com/api/rest/v4/search/../recap-fetch/"
            db.commit()
        mock(client, lambda r: httpx.Response(200, json={"results": []}), seen)
        response = ingest(client, "courtlistener.opinions-search", {"query": "x"})
        assert response.status_code == 422 and "refused before dispatch" in response.json()["detail"]
        assert seen == []
        status, details, _, _ = runs(client)[0]
        assert status == "rejected" and details == {"dispatch_attempted": False, "pre_dispatch_rejected": True}


def test_free_archive_path_and_unavailable_filing_path(tmp_path, monkeypatch):
    docs = [
        {"id": 201, "entry_number": 1, "short_description": "Complaint", "is_available": True,
         "filepath_local": "recap/gov.uscourts.dcd.1234/gov.uscourts.dcd.1234.1.0.pdf", "pacer_doc_id": "045001"},
        {"id": 202, "entry_number": 2, "short_description": "Motion", "is_available": False, "filepath_local": "", "pacer_doc_id": "045002"},
        {"id": 203, "entry_number": 3, "short_description": "Order", "is_available": True,
         "filepath_local": "https://ecf.dcd.uscourts.gov/doc1/045003", "pacer_doc_id": "045003"},
        {"id": 204, "entry_number": 4, "short_description": "Exhibit", "is_available": True,
         "filepath_local": "recap/../../etc/passwd.pdf", "pacer_doc_id": "045004"},
        {"id": 205, "entry_number": 5, "short_description": "Notice", "is_available": "true",
         "filepath_local": "recap/gov.uscourts.dcd.1234/gov.uscourts.dcd.1234.5.0.pdf"},
        {"id": 206, "entry_number": 6, "short_description": "Brief", "is_available": True, "filepath_local": "recap/x.pdf",
         "absolute_url": "https://pacer.uscourts.gov/x"},
    ]
    payload = {"results": [{**CL_RECAP["results"][0], "court_citation_string": "D.D.C.", "recap_documents": docs}]}
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json=payload), seen)
        assert ingest(client, "courtlistener.recap-search", {"query": "x"}).status_code == 200
        filings = {f["metadata"]["entry_number"]: f for f in stored(client, "court-filing")}
        assert filings["1"]["access"]["state"] == "filing-available-free"
        assert filings["1"]["access"]["url"] == "https://storage.courtlistener.com/recap/gov.uscourts.dcd.1234/gov.uscourts.dcd.1234.1.0.pdf"
        for entry in ("2", "3", "4", "5"):
            assert filings[entry]["access"]["state"] == "filing-not-in-archive" and filings[entry]["access"]["url"] is None
        assert "record_url" not in filings["6"]["metadata"]  # an off-host absolute URL is dropped, never linked
        assert filings["1"]["metadata"]["court_citation_string"] == "D.D.C."
        assert len(seen) == 1 and all(r.url.host == "www.courtlistener.com" for r in seen)  # nothing fetched for filings
        assert "uscourts.gov" not in json.dumps(stored(client)).replace('"pacer_doc_id"', "")


# =============================================================================================================
# A02 — operator authorization, service access, rights-aware boundary, generic routes, rollback, retention, secrets

def test_research_ingestion_requires_the_operator_credential_even_where_generic_writes_are_unkeyed(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO), seen)
        assert ingest(client, "govinfo.search", {"query": "x"}, headers={"X-SC-API-Key": "test-secret"}).status_code == 401
        assert ingest(client, "govinfo.search", {"query": "x"}, headers={**W, "X-SC-Operator-Key": "wrong"}).status_code == 401
        assert seen == []
    (tmp_path / "b").mkdir()
    with make_client(tmp_path / "b", monkeypatch, operator_key="") as client:
        client.app.state.settings = dataclasses.replace(client.app.state.settings, write_api_key="")  # unkeyed non-prod writes
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO), seen)
        assert ingest(client, "govinfo.search", {"query": "x"}, headers={}).status_code == 503  # fails closed
        assert seen == []
        runtime = client.app.state.live_data_runtime
        with client.app.state.database.session_factory() as db:  # worker / scheduler / failover paths
            with pytest.raises(LiveDataRuntimeError) as exc:
                asyncio.run(runtime.ingest(db, "govinfo.search", parameters={"query": "x"}, run_type="worker"))
        assert exc.value.status_code == 403 and seen == []


def test_research_connectors_and_their_budgets_are_operator_managed(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = {"configuration": {"required_parameters": ["query"], "request_budget": {"per_minute": 500}}}
        write_only = {"X-SC-API-Key": "test-secret"}
        assert client.patch("/v1/live/connectors/govinfo.search", headers=write_only, json=body).status_code == 401
        assert client.patch("/v1/live/connectors/govinfo.search", headers=W, json=body).status_code == 200
        new = {"id": "rogue.cl", "source_id": "govinfo", "name": "x", "domain": "legal_us", "adapter": "courtlistener_search_v4",
               "base_url": "https://www.courtlistener.com/api/rest/v4/search/"}
        assert client.post("/v1/live/connectors", headers=write_only, json=new).status_code == 401


def test_service_routes_need_the_service_credential_not_public_reads(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        assert client.get("/v1/research-sources/records").status_code == 401
        assert client.get("/v1/research-sources/records", headers={"X-SC-Service-Key": "nope"}).status_code == 401
        client.app.state.settings = dataclasses.replace(client.app.state.settings, public_reads=False)
        ok = client.get("/v1/research-sources/records", headers=S)
        assert ok.status_code == 200 and ok.headers["cache-control"] == "private, no-store"
    (tmp_path / "b").mkdir()
    with make_client(tmp_path / "b", monkeypatch, service_key="") as client:
        assert client.get("/v1/research-sources/records", headers=S).status_code == 503  # fails closed


def test_generic_routes_do_not_expose_research_records_runs_or_raw_payloads(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        run = ingest(client, "govinfo.search", {"query": "clean air"}).json()
        with client.app.state.database.session_factory() as db:
            obs = db.query(LiveDataObservation).filter(LiveDataObservation.domain == "legal_us").all()
            legal = db.query(InternationalLawRecord).all()
            assert obs and legal and not any(o.public for o in obs) and not any(x.public for x in legal)
            obs_id, legal_id = obs[0].id, legal[0].id
        assert client.get("/v1/live/observations/latest?domain=legal_us").json()["items"] == []
        assert client.get("/v1/live/timeseries?metric=us_official_document").json()["items"] == []
        assert client.get(f"/v1/live/observations/{obs_id}").status_code == 404
        assert client.get(f"/v1/live/provenance/{obs_id}").status_code == 404
        assert all(r["connector_id"] != "govinfo.search" for r in client.get("/v1/live/runs").json()["items"])
        assert client.get(f"/v1/live/runs/{run['id']}").status_code == 404
        assert client.get("/v1/international-law/records?limit=100").json()["items"] == []
        assert client.get(f"/v1/international-law/records/{legal_id}").status_code == 404
        assert client.get(f"/v1/international-law/provenance/{legal_id}").status_code == 404
        from app.models import TimeSeriesDefinition, TimeSeriesPoint
        with client.app.state.database.session_factory() as db:  # data fabric is on by default (A02)
            assert client.app.state.settings.data_fabric_enabled and client.app.state.settings.data_fabric_auto_materialize
            assert db.query(TimeSeriesDefinition).filter(TimeSeriesDefinition.domain == "legal_us").count() == 0
            assert db.query(TimeSeriesPoint).count() == 0  # nothing else was ingested in this test
        from app.services.cross_product_exchange import resolve_subject
        with client.app.state.database.session_factory() as db:
            with pytest.raises(ValueError, match="Research-source records"):
                resolve_subject(db, "live-observation", obs_id)
        # the service route is the one way out, and it applies the rights-aware boundary
        assert client.get("/v1/research-sources/records", headers=S).json()["total"] == 3


def test_post_ingestion_flag_rollback_withdraws_served_records_immediately(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        assert ingest(client, "govinfo.search", {"query": "x"}).status_code == 200
        items = client.get("/v1/research-sources/records", headers=S).json()["items"]
        rid = items[0]["record_id"]
        assert client.get(f"/v1/research-sources/records/{rid}", headers=S).status_code == 200
        client.app.state.settings = dataclasses.replace(client.app.state.settings, research_sources_govinfo=False)
        off = client.get("/v1/research-sources/records", headers=S).json()
        assert off["total"] == 0 and off["withheld"] == {"provider-disabled": 3}
        assert client.get(f"/v1/research-sources/records/{rid}", headers=S).status_code == 404
        client.app.state.settings = dataclasses.replace(client.app.state.settings, research_sources_enabled=False)
        assert client.get("/v1/research-sources/records", headers=S).status_code == 404


def test_courtlistener_records_are_withheld_until_owner_terms_approval_even_when_ingested(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json=CL_RECAP))
        assert ingest(client, "courtlistener.recap-search", {"query": "x"}).status_code == 200
        body = client.get("/v1/research-sources/records", headers=S).json()
        assert body["total"] == 0 and body["withheld"] == {"provider-terms-pending-owner-review": 3}
        for record in stored(client):
            assert record["rights"]["redistribution"] == "unknown"
            assert client.get(f"/v1/research-sources/records/{record['record_id']}", headers=S).status_code == 404


def test_freeform_lookup_input_is_not_retained_and_secrets_stay_in_headers(tmp_path, monkeypatch, caplog):
    text = "Private memo: see 576 U.S. 644 and the client's confidential theory."
    echo = [{"citation": "576 U.S. 644", "status": 200, "note": "token cl-test-token echoed",
             "clusters": [{"id": 2812209, "case_name": "Obergefell v. Hodges", "court_id": "scotus",
                           "court": "Supreme Court of the United States", "date_filed": "2015-06-26",
                           "citations": [{"volume": 576, "reporter": "U.S.", "page": "644"}], "absolute_url": "/opinion/2812209/x/"}]}]
    seen = []
    caplog.set_level(logging.DEBUG)
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.citation-lookup", "govinfo.search", "courtlistener.opinions-search")
        mock(client, lambda r: httpx.Response(200, json=echo if "citation" in r.url.path else
                                              {"results": []} if r.url.path.endswith("/search/") else {**GOVINFO, "echo": "gov-test-key"}), seen)
        run = ingest(client, "courtlistener.citation-lookup", {"text": text})
        assert run.status_code == 200, run.text
        assert ingest(client, "govinfo.search", {"query": "confidential search terms"}).status_code == 200
        assert ingest(client, "courtlistener.opinions-search", {"query": "confidential case theory"}).status_code == 200
        assert seen[2].url.params["q"] == "confidential case theory"  # sent to the provider, but never logged or stored
        assert seen[0].headers["authorization"] == "Token cl-test-token" and "cl-test-token" not in str(seen[0].url)
        assert seen[1].headers["x-api-key"] == "gov-test-key" and "gov-test-key" not in str(seen[1].url)
        params = runs(client, "courtlistener.citation-lookup")[0][2]
        assert params["text"]["retained"] is False and params["text"]["length"] == len(text) and len(params["text"]["sha256"]) == 64
        assert runs(client, "govinfo.search")[0][2]["query"]["retained"] is False
        with client.app.state.database.session_factory() as db:
            dumped = json.dumps([[r.payload_json for r in db.query(LiveDataRawRecord).all()],
                                 [r.metadata_json for r in db.query(LiveDataObservation).all()],
                                 [(r.parameters_json, r.details_json, r.error_message) for r in db.query(LiveDataIngestionRun).all()]],
                                default=str)
        for needle in ("confidential", "Private memo", "cl-test-token", "gov-test-key"):
            assert needle not in dumped, needle
            assert needle not in run.text
        logs = "\n".join(r.getMessage() for r in caplog.records)
        assert "cl-test-token" not in logs and "gov-test-key" not in logs and "confidential" not in logs
        assert "HTTP Request: GET https://www.courtlistener.com/api/rest/v4/search/?[redacted]" in logs  # logs were captured


# =============================================================================================================
# A03 — windows, attempted vs pre-dispatch, mandatory caps, upstream throttling, citation limits (SQLite here;
# real cross-process PostgreSQL in tests/test_research_sources_pg_concurrency_sc_rs01.py)

class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def seed_runs(client, cid, n, at, status="completed", details=None):
    with client.app.state.database.session_factory() as db:
        for _ in range(n):
            db.add(LiveDataIngestionRun(connector_id=cid, status=status, started_at=at, details_json=details or {"dispatch_attempted": True}))
        db.commit()


@pytest.mark.parametrize("window,limit,seconds", [("minute", 5, 60), ("hour", 50, 3600), ("day", 125, 86400)])
def test_each_rolling_window_is_inclusive_at_its_boundary_and_releases_just_after(tmp_path, monkeypatch, window, limit, seconds):
    clock = Clock(T0)
    monkeypatch.setattr(live_data, "utcnow", clock)
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search", "courtlistener.recap-search")
        mock(client, lambda r: httpx.Response(200, json={"results": []}), seen)
        # Spread earlier runs so that only the window under test is full.
        spacing = {"minute": 0, "hour": 61, "day": 3601}[window]
        per_bucket = {"minute": 5, "hour": 4, "day": 49}[window]
        placed = 0
        at = T0 - timedelta(seconds=seconds)
        while placed < limit:
            n = min(per_bucket, limit - placed)
            seed_runs(client, "courtlistener.recap-search" if placed % 2 else "courtlistener.opinions-search", n, at)
            placed += n
            at += timedelta(seconds=spacing) if spacing else timedelta(0)
        clock.at = T0  # the oldest seeded run is exactly one window old: still counted
        refused = ingest(client, "courtlistener.opinions-search", {"query": "x"})
        assert refused.status_code == 429 and window in refused.json()["detail"]
        assert seen == []
        clock.at = T0 + timedelta(microseconds=1)  # one microsecond later the oldest run has left the window
        assert ingest(client, "courtlistener.opinions-search", {"query": "x"}).status_code == 200
        assert len(seen) == 1


def test_live_dispatches_are_counted_and_the_sixth_in_a_minute_is_refused_without_dispatch(tmp_path, monkeypatch):
    clock = Clock(T0)
    monkeypatch.setattr(live_data, "utcnow", clock)
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search", "courtlistener.recap-search", "courtlistener.citation-lookup")
        mock(client, lambda r: httpx.Response(200, json=[] if "citation" in r.url.path else {"results": []}), seen)
        codes = []
        for i in range(7):
            clock.at = T0 + timedelta(seconds=i)
            cid = ("courtlistener.opinions-search", "courtlistener.recap-search", "courtlistener.citation-lookup")[i % 3]
            codes.append(ingest(client, cid, {"text": "1 U.S. 1"} if "citation" in cid else {"query": "x"}).status_code)
        assert codes == [200] * 5 + [429, 429] and len(seen) == 5  # one account across all three connectors
        clock.at = T0 + timedelta(seconds=60, microseconds=1)
        assert ingest(client, "courtlistener.opinions-search", {"query": "x"}).status_code == 200
        assert len(seen) == 6


def test_pre_dispatch_rejections_are_tracked_separately_and_consume_no_budget(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search")
        mock(client, lambda r: httpx.Response(200, json={"results": []}), seen)
        assert [ingest(client, "courtlistener.opinions-search", {}).status_code for _ in range(10)] == [422] * 10
        assert [ingest(client, "courtlistener.opinions-search", {"query": "x"}).status_code for _ in range(6)] == [200] * 5 + [429]
        states = [(s, d.get("dispatch_attempted")) for s, d, _, _ in runs(client)]
        assert states.count(("rejected", False)) == 10 and states.count(("completed", True)) == 5 and len(seen) == 5


def test_mandatory_account_caps_cannot_be_loosened_or_regrouped_by_connector_configuration(tmp_path, monkeypatch):
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search", "courtlistener.recap-search")
        loose = {"configuration": {"required_parameters": ["query"], "result_type": "o",
                                   "request_budget": {"per_minute": 500, "per_hour": 5000, "per_day": 50000, "shared_budget_group": "mine"}}}
        assert client.patch("/v1/live/connectors/courtlistener.opinions-search", headers=W, json=loose).status_code == 200
        mock(client, lambda r: httpx.Response(200, json={"results": []}), seen)
        codes = [ingest(client, cid, {"query": "x"}).status_code
                 for cid in ["courtlistener.opinions-search", "courtlistener.recap-search"] * 3]
        assert codes == [200] * 5 + [429] and len(seen) == 5
        with client.app.state.database.session_factory() as db:
            budget = effective_budget(db.get(LiveDataConnector, "courtlistener.opinions-search"))
        assert budget == {"group": "courtlistener-account", "per_minute": 5, "per_hour": 50, "per_day": 125}
        tight = {"configuration": {"required_parameters": ["query"], "result_type": "o", "request_budget": {"per_day": 2}}}
        assert client.patch("/v1/live/connectors/courtlistener.opinions-search", headers=W, json=tight).status_code == 200
        with client.app.state.database.session_factory() as db:
            assert effective_budget(db.get(LiveDataConnector, "courtlistener.opinions-search"))["per_day"] == 2  # may tighten


@pytest.mark.parametrize("retry_after,wait", [("120", 120), ("Sun, 13 Dec 2026 12:03:00 GMT", 180), ("", 60), ("soon", 60)])
def test_upstream_429_stops_dispatch_until_retry_after(tmp_path, monkeypatch, retry_after, wait):
    clock = Clock(T0)
    monkeypatch.setattr(live_data, "utcnow", clock)
    seen = []
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(429, headers={"retry-after": retry_after} if retry_after else {}), seen)
        throttled = ingest(client, "govinfo.search", {"query": "x"})  # A08: throttled is 429, not 502 "unavailable"
        assert throttled.status_code == 429 and throttled.headers["retry-after"] == str(wait)
        clock.at = T0 + timedelta(seconds=wait - 1)
        refused = ingest(client, "govinfo.search", {"query": "x"})
        assert refused.status_code == 429 and "throttling" in refused.json()["detail"] and len(seen) == 1
        clock.at = T0 + timedelta(seconds=wait + 1)
        mock(client, lambda r: httpx.Response(200, json={"results": []}), seen)
        assert ingest(client, "govinfo.search", {"query": "x"}).status_code == 200 and len(seen) == 2


def test_citation_lookup_content_limits_and_per_citation_throttle(tmp_path, monkeypatch):
    clock = Clock(T0)
    monkeypatch.setattr(live_data, "utcnow", clock)
    seen = []
    forty = "; ".join(f"{100 + i} U.S. {i + 1}" for i in range(40))
    assert candidate_citation_count(forty) == 40 and candidate_citation_count("576 U.S. 644, 135 S. Ct. 2584") == 2
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.citation-lookup")
        mock(client, lambda r: httpx.Response(200, json=[]), seen)
        too_many = "; ".join(f"{100 + i} F.3d {i + 1}" for i in range(61))
        over = ingest(client, "courtlistener.citation-lookup", {"text": too_many})
        assert over.status_code == 422 and "60 citations per request" in over.json()["detail"] and seen == []
        assert ingest(client, "courtlistener.citation-lookup", {"text": forty}).status_code == 200
        clock.at = T0 + timedelta(seconds=30)
        second = ingest(client, "courtlistener.citation-lookup", {"text": forty})
        assert second.status_code == 429 and "citations per minute" in second.json()["detail"] and len(seen) == 1
        clock.at = T0 + timedelta(seconds=60, microseconds=1)
        mock(client, lambda r: httpx.Response(200, json=[{"citation": "1 U.S. 1", "status": 429, "clusters": []}]), seen)
        assert ingest(client, "courtlistener.citation-lookup", {"text": forty}).status_code == 200
        clock.at = T0 + timedelta(seconds=90)
        throttled = ingest(client, "courtlistener.citation-lookup", {"text": "1 U.S. 1"})
        assert throttled.status_code == 429 and "throttling" in throttled.json()["detail"] and len(seen) == 2


# =============================================================================================================
# A04 — versioned shared vectors; validation at the read boundary

def test_exported_vectors_match_the_committed_copy_and_core_decisions():
    out = subprocess.run([sys.executable, "scripts/export_research_source_contract_vectors.py"], cwd=BACKEND,
                         capture_output=True, text=True, check=True).stdout
    committed = (BACKEND / "contracts" / "research-source-record-v1.vectors.json").read_text()
    assert out == committed
    data = json.loads(committed)
    assert data["contract_revision"] == "1.1" and len(data["invalid_records"]) >= 40
    for entry in data["valid_records"]:
        validate_record(entry["record"])
    for entry in data["invalid_records"]:
        with pytest.raises(Exception):
            validate_record(entry["record"])


def test_a_stored_record_that_no_longer_conforms_is_withheld_at_the_read_boundary(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        assert ingest(client, "govinfo.search", {"query": "x"}).status_code == 200
        with client.app.state.database.session_factory() as db:
            row = db.query(LiveDataObservation).filter(LiveDataObservation.domain == "legal_us").first()
            meta = json.loads(json.dumps(row.metadata_json))
            meta["research_source_record"]["metadata"]["link"] = "https://ecf.dcd.uscourts.gov/doc1/1"
            row.metadata_json = meta
            rid = row.source_record_id
            db.commit()
        body = client.get("/v1/research-sources/records", headers=S).json()
        assert body["total"] == 2 and body["withheld"] == {"non-conforming": 1}
        assert client.get(f"/v1/research-sources/records/{rid}", headers=S).status_code == 404


# =============================================================================================================
# A05 / A06 — GovInfo access and rights per item; legal identifiers and citation completeness

@pytest.mark.parametrize("collection,package,granule,ids,citation,status", [
    ("PLAW", "PLAW-117publ169", "", {"public_law": "117-169"}, "Pub. L. No. 117-169", "complete"),
    ("PLAW", "PLAW-116pvtl1", "", {"private_law": "116-1"}, "Priv. L. No. 116-1", "complete"),
    ("BILLS", "BILLS-117hr5376enr", "", {"bill": "117-hr-5376-enr"}, "H.R. 5376, 117th Cong.", "complete"),
    ("BILLS", "BILLS-118sjres12is", "", {"bill": "118-sjres-12-is"}, "S.J. Res. 12, 118th Cong.", "complete"),
    ("STATUTE", "STATUTE-136", "STATUTE-136-Pg1818", {"statutes_at_large": "136-1818"}, "136 Stat. 1818", "complete"),
    ("USCODE", "USCODE-2022-title42", "USCODE-2022-title42-chap85-subchapI-partA-sec7401", {"usc_section": "42 USC 7401 (2022 ed.)"},
     "42 U.S.C. § 7401", "complete"),
    ("CFR", "CFR-2023-title40-vol2", "CFR-2023-title40-vol2-sec50-1", {"cfr_section": "40 CFR 50.1 (2023)"}, "40 C.F.R. § 50.1", "complete"),
    ("FR", "FR-2024-01-10", "2024-00123", {"fr_doc_number": "2024-00123"}, "", "incomplete"),
    ("CFR", "CFR-2023-title40-vol2", "", {}, "", "incomplete"),
    ("PLAW", "PLAW-weird", "", {}, "", "incomplete"),
    ("CREC", "CREC-2024-01-10", "", {}, "", "not-applicable"),
])
def test_govinfo_legal_identifiers_come_only_from_documented_id_formats(collection, package, granule, ids, citation, status):
    out = govinfo_legal_citation(collection, package, granule)
    assert out["identifiers"] == ids and out["legal_citation"] == citation and out["citation_status"] == status
    if status == "incomplete":
        assert out["citation_missing"]


def test_govinfo_records_carry_identifiers_metadata_only_access_and_item_rights(tmp_path, monkeypatch):
    payload = {"results": GOVINFO["results"] + [
        {"title": "H.R. 5376 (ENR)", "packageId": "BILLS-117hr5376enr", "collectionCode": "BILLS", "dateIssued": "2022-08-16",
         "governmentAuthor": ["Congress"]},
        {"title": "Air Quality Standards", "packageId": "FR-2024-01-10", "granuleId": "2024-00123", "collectionCode": "FR",
         "dateIssued": "2024-01-10", "governmentAuthor": ["Environmental Protection Agency"]}]}
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "govinfo.search")
        mock(client, lambda r: httpx.Response(200, json=payload))
        assert ingest(client, "govinfo.search", {"query": "x"}).status_code == 200
        served = {x["identifiers"]["govinfo_package"]: x for x in client.get("/v1/research-sources/records?limit=50", headers=S).json()["items"]}
        law = served["PLAW-117publ169"]
        assert law["identifiers"]["public_law"] == "117-169" and law["metadata"]["legal_citation"] == "Pub. L. No. 117-169"
        assert served["CFR-2023-title40-vol2"]["metadata"]["legal_citation"] == "40 C.F.R. § 50.1"
        assert served["CFR-2023-title40-vol2"]["metadata"]["code_edition"] == "2023"
        assert served["BILLS-117hr5376enr"]["metadata"]["legal_citation"] == "H.R. 5376, 117th Cong."
        fr = served["FR-2024-01-10"]
        assert fr["metadata"]["citation_status"] == "incomplete" and "federal-register-page" in fr["metadata"]["citation_missing"]
        for item in served.values():
            assert item["access"]["state"] == "metadata-only" and item["access"]["url"] is None
            assert item["rights"]["redistribution"] == "metadata-only"
            assert item["metadata"]["renditions"] == "not-verified" and item["metadata"]["third_party_rights"] == "not-checked"
            assert item["metadata"]["details_page_url"].startswith("https://www.govinfo.gov/app/details/")


def test_courtlistener_court_citation_string_is_carried_not_derived(tmp_path, monkeypatch):
    rows = {"results": [{"cluster_id": 1, "docket_id": 2, "caseName": "Example Corp. v. Agency", "court": "District Court, District of Columbia",
                         "court_id": "dcd", "court_citation_string": "D.D.C.", "dateFiled": "2024-03-05", "citation": ["700 F. Supp. 3d 1"],
                         "absolute_url": "/opinion/1/x/"},
                        {"cluster_id": 3, "docket_id": 4, "caseName": "No String v. Given", "court": "District Court, D. Nebraska",
                         "court_id": "ned", "dateFiled": "2024-03-05", "citation": [], "absolute_url": "/opinion/3/x/"}]}
    with make_client(tmp_path, monkeypatch) as client:
        enable(client, "courtlistener.opinions-search")
        mock(client, lambda r: httpx.Response(200, json=rows))
        assert ingest(client, "courtlistener.opinions-search", {"query": "x"}).status_code == 200
        by_title = {r["title"]: r for r in stored(client)}
        assert by_title["Example Corp. v. Agency"]["metadata"]["court_citation_string"] == "D.D.C."
        assert "court_citation_string" not in by_title["No String v. Given"]["metadata"]  # never guessed from "ned"
