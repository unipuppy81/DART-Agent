"""기업 목록 수집·정제"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from dart_agent.clients.opendart import DartClient
from dart_agent.processing.company_codes import COMPANY_COLUMNS, parse_companies
from dart_agent.storage.files import find_cached_original, save_original, write_csv, write_json


def _load_companies(client: DartClient, data_dir: Path, refresh: bool) -> list[dict[str, str]]:
    """기업 목록 수집·정제"""

    archive = None if refresh else find_cached_original(data_dir, "company_codes", "zip")
    from_cache = archive is not None
    if archive is None:
        archive = client.get_company_archive()
    original, digest = save_original(data_dir, "company_codes", archive, "zip")
    companies = parse_companies(archive)
    write_csv(data_dir / "curated" / "companies.csv", COMPANY_COLUMNS, companies)
    write_json(
        data_dir / "manifests" / "companies.json",
        {
            "source": "OpenDART corpCode.xml",
            "source_sha256": digest,
            "raw_file": str(original),
            "company_count": len(companies),
            "retrieval_mode": "cache" if from_cache else "api",
            "processed_at_utc": datetime.now(timezone.utc).isoformat(),
            "market_verified": False,
        },
    )
    return companies


