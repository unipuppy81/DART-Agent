"""원본·정제 결과 저장"""

from __future__ import annotations

import csv
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

from dart_agent.core.hashing import sha256


def _atomic_write(path: Path, content: bytes) -> None:
    """임시 파일 저장 후 원자적 교체"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            temporary.write(content)
            temporary_name = temporary.name
        os.replace(temporary_name, path)
    finally:
        if temporary_name and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def save_original(root: Path, category: str, raw: bytes, extension: str) -> tuple[Path, str]:
    """SHA-256 기준 원본 중복 저장 방지"""

    digest = sha256(raw)
    location = root / "raw" / category / f"{digest}.{extension}"
    if not location.exists():
        _atomic_write(location, raw)
    return location, digest


def read_csv(path: Path) -> list[dict[str, str]]:
    """UTF-8 BOM CSV 행 조회"""

    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def find_cached_original(root: Path, category: str, extension: str) -> bytes | None:
    """최근 수집 원본 조회"""

    folder = root / "raw" / category
    if not folder.exists():
        return None
    files = list(folder.glob(f"*.{extension}"))
    if not files:
        return None
    latest = max(files, key=lambda item: item.stat().st_mtime_ns)
    return latest.read_bytes()


def write_csv(path: Path, columns: Iterable[str], rows: list[dict[str, str]]) -> None:
    """UTF-8 BOM CSV 저장"""

    columns = tuple(columns)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="", dir=path.parent, delete=False
        ) as temporary:
            writer = csv.DictWriter(temporary, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            temporary_name = temporary.name
        os.replace(temporary_name, path)
    finally:
        if temporary_name and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    """수집 상태·검증 통계 저장"""

    content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    _atomic_write(path, content)
