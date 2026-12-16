"""SC-RESEARCH-SOURCES-01 GovInfo release track: Codex Phase A A07-A09 (Core side). Offline, synthetic fixtures."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models import LiveDataConnector, LiveDataObservation
from app.routers import research_sources as rs_router
from app.services import live_data

from tests.test_research_sources_sc_rs01 import GOVINFO, S, W, enable, make_client, mock

T0 = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
NO_DATE = {"count": 1, "offsetMark": "x", "results": [
    {"title": "Federal Register notice without dateIssued", "packageId": "FR-2026-08-11", "granuleId": "2026-16335",
     "collectionCode": "FR"}]}
NOINDEX = "noindex, nofollow"


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def ingest(client, params, cid="govinfo.search"):
    return client.post(f"/v1/live/connectors/{cid}/ingest", headers=W, json={"parameters": params, "requested_by": "t"})


def listing(client, **params):
    response = client.get("/v1/research-sources/records", headers=S, params=params)
    assert response.status_code == 200
    return response.json()


# --- A07: one item per record, class filter before pagination -------------------------------------------------

def test_a_record_stored_twice_is_listed_once_newest_copy(tmp_path, monkeypatch):
    clock = Clock(T0)
    monkeypatch.setattr(live_data, "utcnow", clock)
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=NO_DATE))
        assert ingest(client, {"query": "x"}).status_code == 200
        clock.at = T0 + timedelta(hours=2)  # no dateIssued: observed_at = retrieval time, so a second row is stored
        assert ingest(client, {"query": "x"}).status_code == 200
        with client.app.state.database.session_factory() as db:
            assert db.query(LiveDataObservation).filter(LiveDataObservation.domain == "legal_us").count() == 2
        body = listing(client)
        assert body["total"] == 1 and len(body["items"]) == 1
        assert body["items"][0]["provenance"]["retrieved_at"].startswith("2026-12-16T14:00")
        assert body["scan_truncated"] is False


def test_class_filter_applies_before_pagination_and_accepts_several_classes(tmp_path, monkeypatch):
    monkeypatch.setattr(rs_router, "SCAN_BATCH", 1)  # force many small scans: no candidate limit may hide a match
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        assert ingest(client, {"query": "x"}).status_code == 200
        everything = listing(client)
        classes = sorted(i["record_class"] for i in everything["items"])
        assert everything["total"] == 3 and classes == ["legislation", "official-document", "regulation"]
        regulation = listing(client, record_class="regulation", limit=1)
        assert regulation["total"] == 1 and regulation["items"][0]["record_class"] == "regulation"
        both = client.get("/v1/research-sources/records", headers=S,
                          params=[("record_class", "regulation"), ("record_class", "legislation")]).json()
        assert both["total"] == 2 and both["record_class"] == ["legislation", "regulation"]
        page2 = listing(client, limit=1, offset=1)
        assert page2["total"] == 3 and len(page2["items"]) == 1
        monkeypatch.setattr(rs_router, "SCAN_CAP", 2)
        capped = listing(client)
        assert capped["scan_truncated"] is True and capped["total"] == 2


def test_package_and_granule_hits_stay_distinct_records(tmp_path, monkeypatch):
    package_and_granule = {"count": 2, "offsetMark": "x", "results": [
        {"title": "CFR volume", "packageId": "CFR-2023-title40-vol2", "collectionCode": "CFR", "dateIssued": "2023-07-01"},
        {"title": "40 CFR 50.1", "packageId": "CFR-2023-title40-vol2", "granuleId": "CFR-2023-title40-vol2-sec50-1",
         "collectionCode": "CFR", "dateIssued": "2023-07-01"}]}
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=package_and_granule))
        assert ingest(client, {"query": "x"}).status_code == 200
        items = listing(client)["items"]
        assert len({i["record_id"] for i in items}) == 2
        assert sorted(i["metadata"]["result_level"] for i in items) == ["granule", "package"]


# --- A08: throttled / unavailable / oversized are distinct; bodies are capped while streaming ------------------

def test_upstream_5xx_is_unavailable_503_with_retry_after(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(503))
        response = ingest(client, {"query": "x"})
        assert response.status_code == 503 and "unavailable" in response.json()["detail"]
        assert response.headers["retry-after"] == "60" and response.headers["x-robots-tag"] == NOINDEX


def test_budget_refusal_carries_retry_after(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        tight = {"configuration": {"required_parameters": ["query"], "request_budget": {"per_hour": 1}}}
        assert client.patch("/v1/live/connectors/govinfo.search", headers=W, json=tight).status_code == 200
        mock(client, lambda r: httpx.Response(200, json={"results": []}))
        assert ingest(client, {"query": "x"}).status_code == 200
        refused = ingest(client, {"query": "x"})
        assert refused.status_code == 429 and refused.headers["retry-after"] == "3600"


@pytest.mark.parametrize("declared", [True, False])
def test_oversized_body_is_refused_while_streaming(tmp_path, monkeypatch, declared):
    body = b'{"results": [' + b'{"title": "x", "packageId": "PLAW-117publ169"},' * 5000 + b'{}]}'
    sent = []

    def handler(request):
        sent.append(request)
        if declared:
            return httpx.Response(200, content=body, headers={"content-type": "application/json"})
        return httpx.Response(200, stream=httpx.ByteStream(body), headers={"content-type": "application/json"})

    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        with client.app.state.database.session_factory() as db:
            db.get(LiveDataConnector, "govinfo.search").max_response_bytes = 10_000
            db.commit()
        mock(client, handler)
        response = ingest(client, {"query": "x"})
        assert response.status_code == 502 and "10000-byte connector limit" in response.json()["detail"]
        assert len(sent) == 1
        with client.app.state.database.session_factory() as db:
            assert db.query(LiveDataObservation).filter(LiveDataObservation.domain == "legal_us").count() == 0


def test_gzip_body_within_cap_still_parses(tmp_path, monkeypatch):
    import gzip
    import json
    raw = gzip.compress(json.dumps(GOVINFO).encode())
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, content=raw, headers={"content-encoding": "gzip",
                                                                            "content-type": "application/json"}))
        assert ingest(client, {"query": "x"}).status_code == 200
        assert listing(client)["total"] == 3


# --- A09: flag-off routes, error-path crawler/cache headers, rollback with seeded records ----------------------

ROUTES = [("get", "/v1/research-sources/framework", None), ("get", "/v1/research-sources/records", None),
          ("get", "/v1/research-sources/records/rsr:" + "0" * 40, None),
          ("post", "/v1/research-sources/conformance", {"records": [{}]})]


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_research_route_is_404_noindex_with_the_framework_flag_off(tmp_path, monkeypatch, method, path, body):
    with make_client(tmp_path, monkeypatch, enabled=False) as client:
        response = getattr(client, method)(path, headers=S, **({"json": body} if body else {}))
        assert response.status_code == 404
        assert response.headers["x-robots-tag"] == NOINDEX and response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("headers,params,status", [({}, {}, 401), ({"X-SC-Service-Key": "wrong"}, {}, 401),
                                                     (S, {"limit": 0}, 422), (S, {"record_class": "nope"}, 422)])
def test_error_responses_carry_crawler_and_cache_controls(tmp_path, monkeypatch, headers, params, status):
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        response = client.get("/v1/research-sources/records", headers=headers, params=params)
        assert response.status_code in (status, 403)
        assert response.headers["x-robots-tag"] == NOINDEX and response.headers["cache-control"] == "private, no-store"


def test_no_service_key_configured_is_503_noindex(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, providers=("govinfo",), service_key="") as client:
        response = client.get("/v1/research-sources/records", headers=S)
        assert response.status_code == 503 and response.headers["x-robots-tag"] == NOINDEX


def test_rollback_with_seeded_records_framework_off_then_on(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        assert ingest(client, {"query": "x"}).status_code == 200
        record_id = listing(client)["items"][0]["record_id"]
        db_path = tmp_path
    # Roll back: framework flag off, same database with the seeded records still in it.
    with make_client(db_path, monkeypatch, enabled=False) as client:
        assert client.get("/v1/research-sources/records", headers=S).status_code == 404
        assert client.get(f"/v1/research-sources/records/{record_id}", headers=S).status_code == 404
        generic = client.get("/v1/live/observations", params={"domain": "legal_us"})
        assert generic.status_code in (200, 404)
        if generic.status_code == 200:
            assert "legal_us" not in generic.text and record_id not in generic.text
    # Re-enable with the GovInfo provider flag off: the records stay withheld.
    with make_client(db_path, monkeypatch, providers=("courtlistener",)) as client:
        body = listing(client)
        assert body["total"] == 0 and body["withheld"] == {"provider-disabled": 3}
    # Provider flag back on: served again, unchanged.
    with make_client(db_path, monkeypatch, providers=("govinfo",)) as client:
        assert listing(client)["total"] == 3


def test_research_ingest_route_is_noindex_and_scheduler_path_cannot_run_govinfo(tmp_path, monkeypatch):
    import asyncio
    with make_client(tmp_path, monkeypatch, providers=("govinfo",)) as client:
        enable(client, "govinfo.search", review_courtlistener=False)
        mock(client, lambda r: httpx.Response(200, json=GOVINFO))
        assert ingest(client, {"query": "x"}).headers["x-robots-tag"] == NOINDEX
        runtime = client.app.state.live_data_runtime
        with client.app.state.database.session_factory() as db:
            with pytest.raises(live_data.LiveDataRuntimeError) as exc:  # no operator authorization (scheduler/worker)
                asyncio.run(runtime.ingest(db, "govinfo.search", parameters={"query": "x"}, requested_by="scheduler"))
        assert exc.value.status_code == 403
