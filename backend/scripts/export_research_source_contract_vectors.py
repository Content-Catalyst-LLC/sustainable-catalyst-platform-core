"""Export SC-RESEARCH-SOURCES-01 contract parity vectors for executors and consumers in other repositories.

Usage: python scripts/export_research_source_contract_vectors.py > research-source-record-v1.vectors.json
Consumers (Library backend, Workspace) vendor the output and test that their record ids, dedup keys and
validation decisions match Core's. The JSON Schema is included for reference."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.research_sources import (  # noqa: E402
    RECORD_CONTRACT, AccessState, RecordClass, ResearchSourceRecord, dedup_key, make_record_id,
)

CASES = [
    ("provider:openlibrary", "bibliographic-work", {"openlibrary_work": "OL45804W"}),
    ("provider:openlibrary", "bibliographic-edition", {"openlibrary_edition": "OL7353617M", "isbn13": "9780140328721"}),
    ("provider:openlibrary", "bibliographic-edition", {"openlibrary_edition": "OL1M"}),
    ("provider:courtlistener", "judicial-opinion", {"courtlistener_cluster": "2812209", "reporter_citation": "576 U.S. 644"}),
    ("provider:courtlistener-recap", "court-filing", {"courtlistener_recap_document": "111", "pacer_doc_id": "04501234567"}),
    ("provider:govinfo", "legislation", {"govinfo_package": "PLAW-117publ169"}),
    ("provider:govinfo", "regulation", {"govinfo_package": "CFR-2023-title40-vol2", "govinfo_granule": "CFR-2023-title40-vol2-sec50-1"}),
]


def main() -> None:
    vectors = [{"provider_id": p, "record_class": c, "identifiers": i, "dedup_key": dedup_key(c, i),
                "record_id": make_record_id(p, c, i)} for p, c, i in CASES]
    print(json.dumps({
        "contract": RECORD_CONTRACT,
        "record_classes": [x.value for x in RecordClass],
        "access_states": [x.value for x in AccessState],
        "vectors": vectors,
        "json_schema": ResearchSourceRecord.model_json_schema(by_alias=True),
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
