"""사업 설명 문단으로 주제에 맞는 기업 찾기."""
from __future__ import annotations

import math
import re
import sqlite3
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from dart_agent.disclosures.chunking import split_sentences
from dart_agent.disclosures.filing_rag import FilingRagError, _load_chunks, load_manifests
from dart_agent.disclosures.vector_search import SEARCH_MODEL, Embedder

_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(x * y for x, y in zip(a, b)))
INDEX_NAME = "company_profiles.sqlite"
MIN_TEXT = 40
BATCH = 256
MAX_SENTENCES = 7
TERM_BONUS = 0.05
SHARE_SMOOTHING = 3
_ABOUT = re.compile(r"(?:당사|회사|연결실체|지배기업)(?:는|의)[^.]*(?:영위|전문|주요\s*(?:사업|제품)|주력|설립)")
# '당사는 ~ 사업을 영위', '주요 제품은 ~'처럼 하는 일을 밝힌 문장
_STATES = re.compile(r"(?:당사|회사|연결실체|지배기업)(?:는|의)[^.]*(?:영위|주요\s*(?:사업|제품)|주력|주된|주\s*목적|주\s*사업|전문)|"
                     r"(?:전문\s*(?:기업|회사|업체)|업체|기업|회사|소재사|제조사)(?:입니다|로서|로써|이며)")
# 글자 수로 잘려 낱말 중간에서 시작하는 문장
_CUT = re.compile(r"[a-z)\],.]|(?:니다|습니다|은|는|을|를|의|에)[\s.]")
OWN_BUSINESS = re.compile(
    r"당사|회사는|회사의|연결회사|연결실체|종속회사|사업부문|영위|주력|주요\s*(?:제품|사업|서비스|매출)|"
    r"(?:생산|제조|판매|공급|개발|서비스)(?:하고|하여|하는|합니다|ㆍ|·|,)")
# 주제와 글자만 같은 다른 낱말. '전방산업'은 방산이 아님
_LOOKALIKES = {
    "방산": r"(?:전후|전|후|소|예|면)방\s*산업|지방산", "마트": r"스마트", "메모리": r"비\s*메모리", "라면": r"이라면",
    "종이": r"[가-힣]종이", "무기": r"사무기기|의무기록|무기질|무기화학", "전기": r"충전기|발전기|전전기|정전기|무전기|가전기기",
    "축산": r"건축산업", "학원": r"화학원료|과학원|의학원", "원전": r"의원전용|[가-힣]원전체|기원전", "수소": r"특수소재|탄화수소",
    "과자": r"결과자료", "치과": r"장치과", "항공": r"포항공장", "선사": r"[전무개특]선사업|특수선사업",
}
# 결합할 순위의 깊이
RANK_DEPTH = 240
RRF_K = 10
_SCHEMA = """CREATE TABLE IF NOT EXISTS profiles (
    chunk_id TEXT PRIMARY KEY, corp_code TEXT, corp_name TEXT, stock_code TEXT, year INTEGER,
    section_path TEXT, text TEXT, source_url TEXT, vector BLOB)"""


@dataclass(frozen=True)
class Profile:
    """기업의 사업 설명 문단."""

    corp_code: str
    corp_name: str
    stock_code: str
    section_path: str
    text: str
    source_url: str


@dataclass(frozen=True)
class Candidate:
    """후보 기업과 판정에 쓸 공시 문장."""

    profile: Profile
    sentences: tuple[str, ...]
    matches: tuple[bool, ...]
    mentions: int
    # 자기 사업이라고 밝힌 문장에 주제가 나오는지 여부
    stated: bool = False


def is_profile_section(section_path: str) -> bool:
    return "사업의 내용" in section_path and ("사업의 개요" in section_path or "주요 제품" in section_path)


def _profile_chunks(data_dir: Path, year: int) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    latest: dict[str, dict[str, Any]] = {}
    for manifest in load_manifests(data_dir):
        if manifest["year"] != year:
            continue
        known = latest.get(manifest["corp_code"])
        if known is None or manifest["rcept_no"] > known["rcept_no"]:
            latest[manifest["corp_code"]] = manifest
    for manifest in latest.values():
        for chunk in _load_chunks(data_dir, manifest):
            if is_profile_section(chunk["section_path"]) and len(chunk["text"]) >= MIN_TEXT:
                yield manifest, chunk


def build_index(data_dir: Path, *, year: int = 2025, progress: Any = None) -> int:
    """새 문단만 임베딩해 추가."""
    folder = Path(data_dir) / "curated" / "embeddings"
    embedder = Embedder(SEARCH_MODEL, folder / f"{SEARCH_MODEL}.sqlite")
    db = sqlite3.connect(folder / INDEX_NAME)
    try:
        db.execute(_SCHEMA)
        known = {row[0] for row in db.execute("SELECT chunk_id FROM profiles")}
        rows = list(_profile_chunks(Path(data_dir), year))
        pending = [(m, c) for m, c in rows if c["chunk_id"] not in known]
        for start in range(0, len(pending), BATCH):
            batch = pending[start:start + BATCH]
            vectors = embedder.documents([c for _, c in batch])
            db.executemany("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?,?,?,?,?,?)", [
                (c["chunk_id"], m["corp_code"], m["corp_name"], m["stock_code"], year,
                 c["section_path"], c["text"], c["source_url"], v.tobytes())
                for (m, c), v in zip(batch, vectors)])
            db.commit()
            if progress:
                progress(start + len(batch), len(pending))
        # 정정공시로 바뀐 이전 문단 제거
        current = {c["chunk_id"] for _, c in rows}
        db.executemany("DELETE FROM profiles WHERE chunk_id = ?", [(k,) for k in known - current])
        db.commit()
        return len(current)
    finally:
        db.close()
        embedder.close()


class CompanyIndex:
    """메모리에 올린 사업 설명 색인."""

    def __init__(self, data_dir: Path, *, year: int = 2025) -> None:
        folder = Path(data_dir) / "curated" / "embeddings"
        path = folder / INDEX_NAME
        if not path.is_file():
            raise FilingRagError("기업 찾기 색인이 없습니다. scripts/processing/build_company_index.py를 실행하세요.")
        self._cache_path = folder / f"{SEARCH_MODEL}.sqlite"
        self.profiles: list[Profile] = []
        self._vectors: list[array] = []
        db = sqlite3.connect(path)
        try:
            for *fields, blob in db.execute(
                    "SELECT corp_code, corp_name, stock_code, section_path, text, source_url, vector "
                    "FROM profiles WHERE year = ? ORDER BY chunk_id", (year,)):
                self.profiles.append(Profile(*fields))
                self._vectors.append(array("f", blob))
        finally:
            db.close()
        self._by_company: dict[str, list[int]] = {}
        for i, profile in enumerate(self.profiles):
            self._by_company.setdefault(profile.corp_code, []).append(i)

    def share(self, corp_code: str, mentions: int) -> float:
        """사업 설명 문단 수에 견준 언급 비중."""
        return mentions / (len(self._by_company[corp_code]) + SHARE_SMOOTHING)

    def search(self, theme: str, *, keywords: tuple[str, ...] = (), limit: int = 20,
               names: re.Pattern[str] | None = None) -> list[Candidate]:
        """뜻이 가까운 순위와 자기 사업으로 언급한 횟수·비중 순위를 결합."""
        embedder = Embedder(SEARCH_MODEL, self._cache_path)
        try:
            query = embedder.query(", ".join((theme, *keywords)))
        finally:
            embedder.close()
        mentioned = self._matcher(theme, keywords)
        best: dict[str, tuple[float, int]] = {}
        mentions: dict[str, int] = {}
        stated: set[str] = set()
        for i, (profile, vector) in enumerate(zip(self.profiles, self._vectors)):
            score = _dot(query, vector)
            if mentioned(profile.text):
                score += TERM_BONUS
                own = [s for s in split_sentences(profile.text) if mentioned(s)
                       and (OWN_BUSINESS.search(s) or profile.corp_name in s)]
                if own:
                    mentions[profile.corp_code] = mentions.get(profile.corp_code, 0) + len(own)
                    if any(_STATES.search(s) for s in own):
                        stated.add(profile.corp_code)
            if profile.corp_code not in best or score > best[profile.corp_code][0]:
                best[profile.corp_code] = (score, i)
        # 설명이 짧은 회사도 드러나도록 문단 수 대비 언급 비중을 함께 사용
        share = {code: self.share(code, count) for code, count in mentions.items()}
        rankings = (sorted(best, key=lambda code: (-best[code][0], code)),
                    sorted(mentions, key=lambda code: (-mentions[code], code)),
                    sorted(share, key=lambda code: (-share[code], code)))
        fused: dict[str, float] = {}
        for ranking in rankings:
            for rank, code in enumerate(ranking[:RANK_DEPTH], 1):
                fused[code] = fused.get(code, 0.0) + 1 / (RRF_K + rank)
        ordered = sorted(fused, key=lambda code: (-fused[code], code))[:limit]
        # 순위 밖이라도 자기 사업으로 밝힌 회사는 뒤에 붙임
        ordered += [code for code in rankings[1] if code in stated and code not in set(ordered)]
        # 업종이 이름에 드러나는 회사는 순위와 관계없이 포함
        if names:
            chosen = set(ordered)
            ordered += [p.corp_code for p in {p.corp_code: p for p in self.profiles}.values()
                        if names.search(p.corp_name) and p.corp_code not in chosen]
        return [self._candidate(self.profiles[best[code][1]], mentions.get(code, 0), mentioned, code in stated)
                for code in ordered]

    def _matcher(self, theme: str, keywords: tuple[str, ...]) -> Callable[[str], bool]:
        """주제 낱말이 모두 있거나 비슷한말이 있는 글인지 검사."""
        words = theme_terms(theme)
        similar = [k.replace(" ", "") for k in keywords]
        # '친환경유기농'의 경유처럼 짧은 낱말과 영문은 다른 낱말 안에서 세지 않음
        short = [k for k in similar if len(k) <= 2 or k.isascii()]
        bounded = re.compile("|".join(rf"(?<![가-힣A-Za-z0-9]){re.escape(k)}(?![A-Za-z])" for k in short)) if short else None
        long = [k for k in similar if k not in short]
        # '조선내화'처럼 회사명에 든 주제어는 언급으로 세지 않음
        names = sorted((n for n in {p.corp_name for p in self.profiles}
                        if any(w in n for w in (*words, *similar))), key=len, reverse=True)
        parts = [*map(re.escape, names), *(_LOOKALIKES[w] for w in words if w in _LOOKALIKES)]
        masked = re.compile("|".join(parts)) if parts else None

        def mentioned(text: str) -> bool:
            plain = masked.sub(" ", text) if masked else text
            if words and all(w in plain for w in words):
                return True
            if bounded and bounded.search(plain):
                return True
            compact = plain.replace(" ", "")
            return any(k in compact for k in long)

        return mentioned

    def _candidate(self, profile: Profile, mentions: int, mentioned: Callable[[str], bool],
                   stated: bool = False) -> Candidate:
        """회사 소개 문장과 주제가 나오는 자기 사업 문장."""
        pool = [s.strip() for i in self._by_company[profile.corp_code]
                for s in split_sentences(self.profiles[i].text)
                if len(s.strip()) >= 15 and not _CUT.match(s.strip())]
        about = [s for s in pool if _ABOUT.search(s)][:2]
        rated = sorted(pool, key=lambda s: -(2 * mentioned(s) + bool(OWN_BUSINESS.search(s))
                                             + (mentioned(s) and bool(_STATES.search(s)))))
        sentences = tuple(dict.fromkeys([*about, *rated[:MAX_SENTENCES]]))[:MAX_SENTENCES]
        return Candidate(profile, sentences, tuple(mentioned(s) for s in sentences), mentions, stated)


_GENERIC = frozenset({"만드는", "파는", "하는", "제조", "제조하는", "판매하는", "생산하는", "운영하는",
                      "개발하는", "사업", "산업", "분야", "업종", "관련", "쪽"})


def theme_terms(theme: str) -> list[str]:
    """주제에서 뜻이 있는 낱말만 추출."""
    return [w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", theme) if w not in _GENERIC]
