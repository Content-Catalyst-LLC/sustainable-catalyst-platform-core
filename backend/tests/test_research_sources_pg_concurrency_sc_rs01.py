"""SC-RESEARCH-SOURCES-01 A03: request budgets under REAL concurrency — independent OS processes, each with its own
SQLAlchemy engine and PostgreSQL session, sharing one provider account. Dispatches are counted at the (mocked)
transport, so the test measures what would actually leave the machine.

Needs local PostgreSQL server binaries (initdb, pg_ctl). Set SC_CORE_TEST_PG_BINDIR (e.g. /opt/homebrew/opt/postgresql@16/bin)
or use binaries found on PATH or via pg_config. The cluster is disposable: created in a fresh /tmp directory,
listening on a Unix socket only (listen_addresses=''), trust auth, removed afterwards. No network, no provider calls."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import pytest


def _pg_bindir() -> str:
    """Debian and Ubuntu install server tools outside the default PATH."""
    configured = os.getenv("SC_CORE_TEST_PG_BINDIR")
    if configured:
        return configured
    initdb = shutil.which("initdb")
    if initdb:
        return str(Path(initdb).parent)
    pg_config = shutil.which("pg_config")
    if pg_config:
        result = subprocess.run([pg_config, "--bindir"], capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return result.stdout.strip()
    return ""


PG_BINDIR = _pg_bindir()
PORT = 54329 + (os.getpid() % 200)
CL = ("courtlistener.opinions-search", "courtlistener.recap-search", "courtlistener.citation-lookup")


@pytest.fixture(scope="module")
def cluster():
    if not PG_BINDIR or not all(os.access(Path(PG_BINDIR) / name, os.X_OK) for name in ("initdb", "pg_ctl")):
        message = "PostgreSQL server binaries not available (set SC_CORE_TEST_PG_BINDIR)"
        if os.getenv("GITHUB_ACTIONS") == "true":
            pytest.fail(message)
        pytest.skip(message)
    root = Path(tempfile.mkdtemp(prefix="scpg", dir="/tmp"))  # short path: Unix socket names are length-limited
    data, sock = root / "data", root / "s"
    sock.mkdir()
    run = lambda *a: subprocess.run([str(Path(PG_BINDIR) / a[0]), *a[1:]], check=True, capture_output=True, text=True)  # noqa: E731
    run("initdb", "-D", str(data), "-A", "trust", "-U", "postgres", "--no-locale", "-E", "UTF8")
    run("pg_ctl", "-D", str(data), "-l", str(root / "log"), "-w", "-o",
        f"-k {sock} -c listen_addresses='' -p {PORT} -c fsync=off -c max_connections=100", "start")
    try:
        yield sock
    finally:
        subprocess.run([str(Path(PG_BINDIR) / "pg_ctl"), "-D", str(data), "-w", "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)


def _url(sock, db):
    return f"postgresql+psycopg://postgres@/{db}?host={sock}&port={PORT}"


def _settings(url):
    from app.config import Settings
    return Settings(environment="test", database_url=url, write_api_key="w", public_reads=True, cors_origins=("http://testserver",),
                    max_graph_depth=3, page_size_max=200, scientific_object_storage_root="/tmp/sc-unused-so",
                    research_sources_enabled=True, research_sources_courtlistener=True, research_sources_govinfo=True,
                    courtlistener_api_token="cl-test-token", govinfo_api_key="gov-test-key",
                    research_sources_operator_key="op", research_sources_service_key="svc")


def _prepare(sock, db, monkeypatch, seed=None):
    import psycopg
    with psycopg.connect(f"host={sock} port={PORT} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{db}"')
        conn.execute(f'CREATE DATABASE "{db}"')
    for name in ("SC_CORE_RESEARCH_SOURCES_ENABLED", "SC_CORE_RESEARCH_SOURCES_COURTLISTENER", "SC_CORE_RESEARCH_SOURCES_GOVINFO"):
        monkeypatch.setenv(name, "true")
    from app.main import create_app
    from app.models import LiveDataConnector, LiveDataIngestionRun, LiveDataSource
    app = create_app(_settings(_url(sock, db)))  # runs the real migrations + catalog seed on PostgreSQL
    with app.state.database.session_factory() as s:
        assert s.get_bind().dialect.name == "postgresql"
        for cid in (*CL, "govinfo.search"):
            row = s.get(LiveDataConnector, cid)
            row.enabled, row.status = True, "active"
        s.get(LiveDataSource, "courtlistener").review_status = "APPROVED_WITH_ATTRIBUTION"
        for cid, count, age in seed or ():
            now = datetime.now(timezone.utc)
            for i in range(count):
                s.add(LiveDataIngestionRun(connector_id=cid, status="completed", started_at=now - age - timedelta(seconds=i),
                                           details_json={"dispatch_attempted": True}))
        s.commit()
    app.state.database.engine.dispose()


def _worker(url, cids, barrier, dispatch_log, results, delay, check_delay):
    """One OS process = one engine = independent PostgreSQL sessions."""
    import httpx
    from app.database import Database
    from app.services.live_data import LiveDataRuntime, LiveDataRuntimeError

    # Widen the check-then-record window so that, without database serialization, racing processes would all pass
    # the budget check before any of them is counted (the mutation run in the evidence shows exactly that).
    original_check = LiveDataRuntime._enforce_request_budget

    def slow_check(self, *args, **kwargs):
        original_check(self, *args, **kwargs)
        time.sleep(check_delay)

    LiveDataRuntime._enforce_request_budget = slow_check

    def handler(request):
        with open(dispatch_log, "a", encoding="utf-8") as fh:  # O_APPEND: one line per request that reached the transport
            fh.write(f"{os.getpid()} {request.method} {request.url.path}\n")
        time.sleep(delay)  # hold the request open so racing processes overlap
        return httpx.Response(200, json=[] if "citation" in request.url.path else {"results": []})

    database = Database(url)
    runtime = LiveDataRuntime(_settings(url), transport=httpx.MockTransport(handler))
    barrier.wait()
    out = []
    for cid in cids:
        params = {"text": "576 U.S. 644"} if "citation" in cid else {"query": "x"}
        with database.session_factory() as db:
            try:
                asyncio.run(runtime.ingest(db, cid, parameters=params, operator_authorized=True))
                out.append("ok")
            except LiveDataRuntimeError as exc:
                out.append(str(exc.status_code))
    results.put(out)
    database.engine.dispose()


def _race(sock, db, tmp_path, processes=12, per_process=2, delay=0.2, cids=CL, check_delay=0.3):
    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(processes), ctx.Queue()
    log = tmp_path / f"{db}-dispatch.log"
    log.touch()
    procs = [ctx.Process(target=_worker, args=(_url(sock, db), [cids[(i + j) % len(cids)] for j in range(per_process)],
                                               barrier, str(log), results, delay, check_delay)) for i in range(processes)]
    for p in procs:
        p.start()
    outcomes = [x for _ in procs for x in results.get(timeout=300)]
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    dispatched = [line for line in log.read_text().splitlines() if line]
    return outcomes, dispatched


def _counted_runs(sock, db):
    import psycopg
    with psycopg.connect(f"host={sock} port={PORT} user=postgres dbname={db}") as conn:
        return conn.execute("SELECT count(*) FROM live_data_ingestion_runs WHERE connector_id LIKE 'courtlistener.%' "
                            "AND status <> 'rejected' AND started_at > now() - interval '30 seconds'").fetchone()[0]


def test_minute_cap_holds_across_independent_postgres_sessions(cluster, tmp_path, monkeypatch):
    _prepare(cluster, "minute", monkeypatch)
    outcomes, dispatched = _race(cluster, "minute", tmp_path)
    assert outcomes.count("ok") == 5 and outcomes.count("429") == 19, outcomes
    assert len(dispatched) == 5 and len({line.split()[0] for line in dispatched}) >= 1
    assert _counted_runs(cluster, "minute") == 5


def test_hour_cap_holds_across_independent_postgres_sessions(cluster, tmp_path, monkeypatch):
    # 48 dispatches already in the last hour (none in the last minute): only 2 more may leave, whoever races.
    _prepare(cluster, "hour", monkeypatch, seed=[("courtlistener.opinions-search", 48, timedelta(minutes=10))])
    outcomes, dispatched = _race(cluster, "hour", tmp_path)
    assert outcomes.count("ok") == 2 and len(dispatched) == 2, outcomes


def test_day_cap_holds_across_independent_postgres_sessions(cluster, tmp_path, monkeypatch):
    # 123 dispatches in the last day (none in the last hour): only 2 more may leave.
    _prepare(cluster, "day", monkeypatch, seed=[("courtlistener.recap-search", 123, timedelta(hours=3))])
    outcomes, dispatched = _race(cluster, "day", tmp_path)
    assert outcomes.count("ok") == 2 and len(dispatched) == 2, outcomes


def test_citation_content_cap_holds_across_independent_postgres_sessions(cluster, tmp_path, monkeypatch):
    # Seed 59 citations in 2 runs in the last minute. The request cap (5/min) would allow 3 more requests, but the
    # citation cap (60/min) allows only 1 more citation: exactly 1 dispatch, whoever races.
    _prepare(cluster, "cites", monkeypatch)
    import psycopg
    with psycopg.connect(f"host={cluster} port={PORT} user=postgres dbname=cites") as conn:
        for n in (30, 29):
            conn.execute("INSERT INTO live_data_ingestion_runs (id, connector_id, run_type, status, requested_by, parameters_json, "
                         "records_received, records_created, records_updated, records_rejected, details_json, started_at) "
                         "VALUES (gen_random_uuid()::text, 'courtlistener.citation-lookup', 'manual', 'completed', 'seed', '{}', 0, 0, 0, 0, "
                         "%s::json, now() - interval '5 seconds')", (f'{{"dispatch_attempted": true, "citations_submitted": {n}}}',))
        conn.commit()
    outcomes, dispatched = _race(cluster, "cites", tmp_path, processes=8, per_process=1,
                                 cids=("courtlistener.citation-lookup",))
    assert outcomes.count("ok") == 1 and len(dispatched) == 1, outcomes


def test_separate_accounts_do_not_block_each_other(cluster, tmp_path, monkeypatch):
    _prepare(cluster, "groups", monkeypatch)
    outcomes, dispatched = _race(cluster, "groups", tmp_path, processes=6, per_process=2,
                                 cids=("courtlistener.opinions-search", "govinfo.search"))
    gov = [d for d in dispatched if d.endswith("/search")]
    cl = [d for d in dispatched if d.endswith("/search/")]
    assert len(cl) == 5 and len(gov) == 6, dispatched  # CourtListener capped at 5/min; GovInfo (1,000/h) unaffected
