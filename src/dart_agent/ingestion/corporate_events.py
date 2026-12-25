"""주요사항보고서 목록과 사건별 상세 수집. 이미 받은 것은 새 공시가 있을 때만 다시 받음."""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError
from dart_agent.events.kinds import BY_CODE, EventKind, is_original, kind_of_report
from dart_agent.storage.files import _atomic_write

MARKETS = ("Y", "K")
FOLDER = Path("raw") / "corporate_events"
# 접수일 순서가 필요하고 상세에 결정일이 없는 종류
NEEDS_FIRST_DATE = frozenset({"paid_increase", "mixed_increase"})


def quarters(start: date, end: date) -> list[tuple[str, str]]:
    """목록 조회 한도(3개월)에 맞춘 분기 구간."""
    ranges = []
    while start <= end:
        month = (start.month - 1) // 3 * 3 + 4
        following = date(start.year + (month > 12), (month - 1) % 12 + 1, 1)
        last = min(following - timedelta(days=1), end)
        ranges.append((f"{start:%Y%m%d}", f"{last:%Y%m%d}"))
        start = following
    return ranges


_SUBMITTED = re.compile(r"최초\s*제출일\D{0,20}?(\d{4})\D{1,4}(\d{1,2})\D{1,4}(\d{1,2})")


def first_submitted(archive: bytes) -> str:
    """정정공시 원문의 최초제출일(YYYYMMDD)."""
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        for name in files.namelist():
            raw = files.read(name)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("cp949", "replace")
            if match := _SUBMITTED.search(re.sub(r"<[^>]+>|&nbsp;", " ", text)):
                return f"{int(match[1]):04d}{int(match[2]):02d}{int(match[3]):02d}"
    return ""


def _read(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Collector:
    """호출 수와 간격을 지키며 원본을 저장."""

    def __init__(self, client: DartClient, data_dir: Path, *, delay: float = 0.7, max_calls: int = 8000,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._client, self._root = client, Path(data_dir) / FOLDER
        self._delay, self._max_calls, self._sleep = delay, max_calls, sleep
        self.stats: Counter[str] = Counter()

    def _spend(self) -> None:
        if self.stats["calls"] >= self._max_calls:
            raise DartLimitError(f"이번 실행의 호출 한도 {self._max_calls}회에 도달했습니다. 다시 실행하면 이어서 받습니다.")
        if self.stats["calls"]:
            self._sleep(self._delay)
        self.stats["calls"] += 1

    def _save(self, path: Path, content: dict[str, Any]) -> None:
        content = {**content, "collected_at_utc": datetime.now(timezone.utc).isoformat()}
        _atomic_write(path, json.dumps(content, ensure_ascii=False).encode("utf-8"))

    def filings(self, start: date, end: date) -> list[dict[str, str]]:
        """기간의 주요사항보고서 목록. 끝난 분기는 저장본을 재사용."""
        rows: list[dict[str, str]] = []
        for first, last in quarters(start, end):
            for market in MARKETS:
                path = self._root / "lists" / f"{market}_{first}_{last}.json"
                saved = _read(path)
                # 구간의 마지막 날 이후에 받은 저장본만 완결로 봄
                if not saved or saved["collected_at_utc"][:10].replace("-", "") <= last:
                    found, page, pages = [], 1, 1
                    while page <= pages:
                        self._spend()
                        payload = self._client.get_filing_list(first, last, "B", market, page)
                        found += payload.get("list") or []
                        pages, page = int(payload.get("total_page") or 0), page + 1
                    saved = {"list": found}
                    self._save(path, saved)
                rows += saved["list"]
        return rows

    def detail(self, kind: EventKind, corp_code: str, start: str, end: str, latest: str) -> None:
        """한 회사의 한 종류 상세. 목록의 최신 접수번호까지 반영된 저장본은 건너뜀."""
        path = self._root / "details" / kind.code / f"{corp_code}.json"
        saved = _read(path)
        if saved and saved["start"] == start and saved["latest_listed"] >= latest:
            self.stats["skipped"] += 1
            return
        self._spend()
        rows = self._client.get_event_details(kind.endpoint, corp_code, start, end).get("list") or []
        self._save(path, {"kind": kind.code, "corp_code": corp_code, "start": start, "end": end,
                          "latest_listed": latest, "list": rows})
        self.stats["details"] += 1

    def first_dates(self, kind: EventKind, corp_code: str, originals: Iterable[str]) -> None:
        """최초접수일로 조회해 정정된 사건의 처음 공시일을 확인."""
        detail = _read(self._root / "details" / kind.code / f"{corp_code}.json") or {"list": []}
        finals = {row["rcept_no"] for row in detail["list"]}
        path = self._root / "first_dates" / kind.code / f"{corp_code}.json"
        saved = _read(path) or {"dates": {}}
        dates = {k: v for k, v in saved["dates"].items() if k in finals}
        days = sorted({number[:8] for number in originals})
        for number in finals - set(dates):
            if number[:8] in days and number in originals:
                dates[number] = number[:8]
        left = finals - set(dates)
        if len(finals) == 1 and len(days) == 1:
            dates[next(iter(finals))], left = days[0], set()
        for day in days:
            if not left:
                break
            if day in dates.values() and list(dates.values()).count(day) >= sum(n[:8] == day for n in originals):
                continue
            self._spend()
            for row in self._client.get_event_details(kind.endpoint, corp_code, day, day).get("list") or []:
                dates[row["rcept_no"]] = day
                left.discard(row["rcept_no"])
        for number in sorted(left):
            # 하루 단위 조회로 못 찾은 정정공시는 원문에 적힌 최초제출일을 사용
            self._spend()
            if day := first_submitted(self._client.get_document(number)):
                dates[number] = day
        self._save(path, {"kind": kind.code, "corp_code": corp_code, "dates": dates})


def plan(rows: list[dict[str, str]], companies: set[str]) -> dict[tuple[str, str], list[dict[str, str]]]:
    """수집 대상 회사의 (종류, 회사)별 공시."""
    groups: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        kind = kind_of_report(row["report_nm"])
        if kind and row["corp_code"] in companies:
            groups[kind.code, row["corp_code"]].append(row)
    return dict(sorted(groups.items()))


def collect(collectors: list[Collector], companies: set[str], start: date, end: date,
            progress: Callable[[int, int], None] | None = None) -> Counter[str]:
    """목록을 받고 새 공시가 있는 회사의 상세만 수집. 수집기마다 나눠서 받음."""
    groups = list(plan(collectors[0].filings(start, end), companies).items())
    first, last = f"{start:%Y%m%d}", f"{end:%Y%m%d}"

    def work(number: int) -> None:
        collector = collectors[number]
        share = groups[number::len(collectors)]
        for done, ((code, corp_code), rows) in enumerate(share, 1):
            kind = BY_CODE[code]
            try:
                collector.detail(kind, corp_code, first, last, max(row["rcept_no"] for row in rows))
                if code in NEEDS_FIRST_DATE:
                    collector.first_dates(kind, corp_code,
                                          {r["rcept_no"] for r in rows if is_original(r["report_nm"])})
            except DartLimitError:
                raise
            except DartAPIError as exc:
                collector.stats["failed"] += 1
                print(f"실패 {kind.name} {corp_code}: {exc}", flush=True)
            if progress and not number and done % 100 == 0:
                progress(done, len(share))

    with ThreadPoolExecutor(len(collectors)) as pool:
        list(pool.map(work, range(len(collectors))))
    return sum((c.stats for c in collectors), Counter())
