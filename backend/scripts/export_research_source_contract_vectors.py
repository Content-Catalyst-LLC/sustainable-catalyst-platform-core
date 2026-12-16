"""Export SC-RESEARCH-SOURCES-01 contract parity vectors for executors and consumers in other repositories.

Usage: python scripts/export_research_source_contract_vectors.py > research-source-record-v1.vectors.json
Consumers (Library backend, Workspace) vendor the output byte for byte and test that their record ids, dedup keys and
validation decisions match Core's (A04, Codex Phase A): every ``valid_records`` entry must be accepted and every
``invalid_records`` entry rejected by each consumer's validator. The JSON Schema is included for reference; the
semantic invariants the schema cannot express are exercised by the invalid records."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.research_sources import (  # noqa: E402
    RECORD_CONTRACT, RECORD_CONTRACT_REVISION, AccessState, RecordClass, ResearchSourceRecord, dedup_key,
    make_record_id, validate_record,
)

CASES = [
    ("provider:openlibrary", "bibliographic-work", {"openlibrary_work": "OL45804W"}),
    ("provider:openlibrary", "bibliographic-edition", {"openlibrary_edition": "OL7353617M", "isbn13": "9780140328721"}),
    ("provider:openlibrary", "bibliographic-edition", {"openlibrary_edition": "OL1M"}),
    ("provider:courtlistener", "judicial-opinion", {"courtlistener_cluster": "2812209", "reporter_citation": "576 U.S. 644"}),
    ("provider:courtlistener-recap", "court-filing", {"courtlistener_recap_document": "111", "pacer_doc_id": "04501234567"}),
    ("provider:govinfo", "legislation", {"govinfo_package": "PLAW-117publ169"}),
    ("provider:govinfo", "legislation", {"govinfo_package": "PLAW-117publ169", "public_law": "117-169"}),
    ("provider:govinfo", "regulation", {"govinfo_package": "CFR-2023-title40-vol2", "govinfo_granule": "CFR-2023-title40-vol2-sec50-1"}),
    ("provider:govinfo", "regulation", {"govinfo_package": "CFR-2023-title40-vol2", "govinfo_granule": "CFR-2023-title40-vol2-sec50-1",
                                        "cfr_section": "40 CFR 50.1 (2023)"}),
    ("provider:govinfo", "regulation", {"govinfo_package": "FR-2024-01-10", "govinfo_granule": "2024-00123", "fr_doc_number": "2024-00123"}),
]

T = "2026-12-13T12:00:00Z"
SHA = "0" * 64


def _rec(provider, rc, ids, **over):
    base = {"schema": RECORD_CONTRACT, "record_id": make_record_id(provider, rc, ids), "record_class": rc,
            "provider_id": provider, "title": "Vector record", "contributors": [], "issued": "2020", "identifiers": ids,
            "metadata": {}, "subjects": [], "relationships": [],
            "access": {"state": "metadata-only", "url": None, "checked_at": T, "basis": "vector fixture"},
            "rights": {"license_label": "vector", "attribution": "vector", "redistribution": "metadata-only", "terms_reference": "ref"},
            "provenance": {"provider_id": provider, "executor": "library-backend", "executor_version": "v",
                           "endpoint": "https://openlibrary.org/books/OL7353617M.json", "retrieved_at": T, "response_sha256": SHA},
            "record_is_not_evidence": True, "metadata_availability_is_not_full_text": True}
    for key, value in over.items():
        base[key] = value
    return base


EDITION = _rec("provider:openlibrary", "bibliographic-edition", {"openlibrary_edition": "OL7353617M", "isbn13": "9780140328721"},
               contributors=[{"role": "author", "literal": "Roald Dahl"}], metadata={"edition_status": "verified", "publisher": "Puffin"},
               access={"state": "full-text-restricted", "url": "https://archive.org/details/fantasticmrfox00dahl", "checked_at": T,
                       "basis": "Open Library ebook_access=printdisabled (reported for this edition)"},
               provenance={"provider_id": "provider:openlibrary", "executor": "library-backend", "executor_version": "v",
                           "endpoint": "https://openlibrary.org/books/OL7353617M.json", "retrieved_at": T, "response_sha256": SHA,
                           "cache_status": "fresh-cache",
                           "supporting_lookups": [{"purpose": "author-names-and-access", "endpoint": "https://openlibrary.org/search.json?q=edition_key%3AOL7353617M",
                                                   "retrieved_at": T, "response_sha256": "1" * 64}]})
OPINION = _rec("provider:courtlistener", "judicial-opinion", {"courtlistener_cluster": "2812209", "reporter_citation": "576 U.S. 644"},
               metadata={"court": "Supreme Court of the United States", "court_citation_string": "SCOTUS"},
               access={"state": "full-text-public", "url": "https://www.courtlistener.com/opinion/2812209/x/", "checked_at": T, "basis": "fixture"},
               rights={"license_label": "x", "attribution": "y", "redistribution": "unknown", "terms_reference": "ref"},
               provenance={"provider_id": "provider:courtlistener", "executor": "core-live-data", "executor_version": "v",
                           "endpoint": "https://www.courtlistener.com/api/rest/v4/search/", "retrieved_at": T, "response_sha256": SHA})
LAW = _rec("provider:govinfo", "legislation", {"govinfo_package": "PLAW-117publ169", "public_law": "117-169"},
           metadata={"issuing_body": "Congress", "legal_citation": "Pub. L. No. 117-169", "citation_status": "complete"},
           provenance={"provider_id": "provider:govinfo", "executor": "core-live-data", "executor_version": "v",
                       "endpoint": "https://api.govinfo.gov/search", "retrieved_at": T, "response_sha256": SHA})


def _mut(record, path, value=..., delete=False, recompute=False):
    out = copy.deepcopy(record)
    node = out
    for key in path[:-1]:
        node = node[key]
    if delete:
        node.pop(path[-1], None)
    else:
        node[path[-1]] = value
    if recompute:
        out["record_id"] = make_record_id(out["provider_id"], out["record_class"], out["identifiers"])
    return out


INVALID = [
    ("missing-rights", _mut(EDITION, ["rights"], delete=True)),
    ("rights-unknown-redistribution-value", _mut(EDITION, ["rights", "redistribution"], "free-for-all")),
    ("rights-empty-attribution", _mut(EDITION, ["rights", "attribution"], "")),
    ("missing-provenance", _mut(EDITION, ["provenance"], delete=True)),
    ("provenance-provider-mismatch", _mut(EDITION, ["provenance", "provider_id"], "provider:govinfo")),
    ("provenance-endpoint-with-credential", _mut(EDITION, ["provenance", "endpoint"], "https://api.govinfo.gov/search?api_key=SECRET")),
    ("provenance-endpoint-userinfo", _mut(EDITION, ["provenance", "endpoint"], "https://user:pw@openlibrary.org/books/x.json")),
    ("provenance-endpoint-not-https", _mut(EDITION, ["provenance", "endpoint"], "http://openlibrary.org/books/OL7353617M.json")),
    ("provenance-bad-digest", _mut(EDITION, ["provenance", "response_sha256"], "abc")),
    ("provenance-unknown-executor", _mut(EDITION, ["provenance", "executor"], "browser")),
    ("provenance-missing-retrieved-at", _mut(EDITION, ["provenance", "retrieved_at"], delete=True)),
    ("provenance-bad-cache-status", _mut(EDITION, ["provenance", "cache_status"], "maybe")),
    ("provenance-supporting-lookup-bad-digest", _mut(EDITION, ["provenance", "supporting_lookups", 0, "response_sha256"], "x")),
    ("provenance-extra-key", _mut(EDITION, ["provenance", "note"], "x")),
    ("access-not-in-archive-with-url", _mut(OPINION, ["access"], {"state": "filing-not-in-archive", "url": "https://storage.courtlistener.com/x.pdf",
                                                                  "checked_at": T, "basis": "fixture"})),
    ("access-openable-without-url", _mut(OPINION, ["access", "url"], None)),
    ("access-openable-http-url", _mut(OPINION, ["access", "url"], "http://www.courtlistener.com/opinion/1/x/")),
    ("access-pacer-url", _mut(OPINION, ["access"], {"state": "filing-available-free", "url": "https://ecf.dcd.uscourts.gov/doc1/1",
                                                    "checked_at": T, "basis": "fixture"})),
    ("access-missing-checked-at", _mut(EDITION, ["access", "checked_at"], delete=True)),
    ("access-basis-too-short", _mut(EDITION, ["access", "basis"], "x")),
    ("access-unknown-state", _mut(EDITION, ["access", "state"], "open-access")),
    ("access-extra-key", _mut(EDITION, ["access", "license"], "x")),
    ("metadata-pacer-url", _mut(OPINION, ["metadata", "link"], "https://pacer.uscourts.gov/x")),
    ("missing-required-court", _mut(OPINION, ["metadata"], {})),
    ("missing-required-issuing-body", _rec("provider:govinfo", "official-document", {"govinfo_package": "CREC-2024-01-10"})),
    ("record-id-not-deterministic", _mut(EDITION, ["record_id"], "rsr:" + "1" * 40)),
    ("record-id-bad-shape", _mut(EDITION, ["record_id"], "rsr:XYZ")),
    ("wrong-contract", _mut(EDITION, ["schema"], "sc.core.research-source-record.v0")),
    ("unknown-record-class", _mut(EDITION, ["record_class"], "podcast")),
    ("empty-title", _mut(EDITION, ["title"], "")),
    ("bad-issued", _mut(EDITION, ["issued"], "13/12/2026")),
    ("identifier-bad-key", _mut(EDITION, ["identifiers", "Bad-Key"], "1", recompute=True)),
    ("identifier-empty-value", _mut(EDITION, ["identifiers", "oclc"], " ", recompute=False)),
    ("no-identifiers", _mut(EDITION, ["identifiers"], {})),
    ("edition-status-invalid", _mut(EDITION, ["metadata", "edition_status"], "probably")),
    ("contributor-without-name", _mut(EDITION, ["contributors"], [{"role": "author"}])),
    ("contributor-unknown-role", _mut(EDITION, ["contributors"], [{"role": "ghost", "literal": "x"}])),
    ("relationship-unknown-relation", _mut(EDITION, ["relationships"], [{"relation": "likes", "target_class": "person", "target_identifier": "x"}])),
    ("not-evidence-flag-false", _mut(EDITION, ["record_is_not_evidence"], False)),
    ("metadata-full-text-flag-false", _mut(EDITION, ["metadata_availability_is_not_full_text"], False)),
    ("extra-top-level-key", _mut(EDITION, ["verified"], True)),
]


def main() -> None:
    vectors = [{"provider_id": p, "record_class": c, "identifiers": i, "dedup_key": dedup_key(c, i),
                "record_id": make_record_id(p, c, i)} for p, c, i in CASES]
    valid = [{"name": n, "record": r} for n, r in (("edition-with-supporting-lookup", EDITION), ("opinion", OPINION), ("public-law", LAW))]
    for entry in valid:
        validate_record(entry["record"])  # the exporter refuses to publish a vector Core itself would reject
    invalid = []
    for name, record in INVALID:
        try:
            validate_record(record)
        except Exception:
            invalid.append({"name": name, "record": record})
            continue
        raise SystemExit(f"invalid vector {name!r} is accepted by Core")
    print(json.dumps({
        "contract": RECORD_CONTRACT,
        "contract_revision": RECORD_CONTRACT_REVISION,
        "record_classes": [x.value for x in RecordClass],
        "access_states": [x.value for x in AccessState],
        "vectors": vectors,
        "valid_records": valid,
        "invalid_records": invalid,
        "json_schema": ResearchSourceRecord.model_json_schema(by_alias=True),
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
