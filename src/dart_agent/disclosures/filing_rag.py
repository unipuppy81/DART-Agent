"""OpenDART 원문 ZIP -> 제한된 본문 청크 -> 근거 중심 검색.

원문 검색 결과는 재무데이터 품질 PASS와 별개의 정보이며, 표 수치나 위험도 판정을 생성하지 않는다.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from dart_agent.clients.opendart import DartAPIError, DartClient, DartLimitError

PARSER_VERSION = "filing-paragraphs-1.0"
ZIP_LIMIT = 80 * 1024 * 1024
UNCOMPRESSED_LIMIT = 200 * 1024 * 1024
FILE_LIMIT = 55 * 1024 * 1024
MAX_ENTRIES = 80
MAX_CHUNKS = 20000
MAX_CHUNK_LENGTH = 950
DOC_ID = re.compile(r"\d{14}\Z")
CORP_ID = re.compile(r"\d{8}\Z")
STOCK_ID = re.compile(r"[0-9A-Z]{6}\Z")
TERMS = re.compile(r"[가-힣]{2,}|[a-zA-Z]{2,}|\d{2,}")
STOP = frozenset({"삼성전자", "주요", "해줘", "알려줘", "설명해줘", "관련", "대한", "대해", "2025년", "2025", "보고서", "사업보고서", "분석", "내용", "무엇", "어떤", "있나요", "있는", "기업", "회사", "원문", "공시", "및", "정보", "에서", "주세요"})
SOURCE_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={}"


class FilingRagError(ValueError):
    """사용자 입력·원문 파싱·색인 관련 오류."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
    """실패 시 완료된 파일만 검색하도록 임시 파일을 같은 폴더에서 교체한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".tmp_", delete=False) as stream:
            tmp_path = Path(stream.name)
            stream.write(content)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


class _FilingTextParser(HTMLParser):
    """DART XML/HTML 혼합 본문에서 표와 실행 태그를 제거하고 문단 근거를 보존한다."""

    HEADING = frozenset({"title", "subtitle", "h1", "h2", "h3", "h4", "h5", "h6"})
    BLOCK = frozenset({"p", "div", "li", "br", "section", "section-1", "section-2", "section-3", "section-4", "section-5", "section-6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[dict[str, Any]] = []
        self._buffer: list[str] = []
        self._heading_buffer: list[str] = []
        self._heading_depth = 0
        self._skips: list[str] = []
        self._section_levels: list[str] = []
        self._section_names: list[str] = []
        self._active_section = "본문"

    def _section(self) -> str:
        path = " / ".join(name for name in self._section_names if name)
        return path or self._active_section

    def _flush(self) -> None:
        text = _clean("".join(self._buffer))
        self._buffer.clear()
        if len(text) < 24:
            return
        if not re.search(r"[가-힣A-Za-z]", text):
            return
        # 원문 길이가 매우 긴 단락도 청크 길이를 일정하게 유지한다.
        for pos in range(0, len(text), MAX_CHUNK_LENGTH):
            part = text[pos:pos + MAX_CHUNK_LENGTH]
            if len(part) >= 24:
                self.paragraphs.append({"section": self._section(), "text": part})
        if len(self.paragraphs) > MAX_CHUNKS:
            raise FilingRagError("공시 본문 단락 수가 안전 제한을 초과했습니다.")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"table", "script", "style", "textarea", "form"}:
            self._flush()
            self._skips.append(tag)
            return
        if self._skips:
            return
        if re.fullmatch(r"section(?:-\d+)?", tag):
            self._flush()
            self._section_levels.append(tag)
            self._section_names.append("")
        if tag in self.HEADING:
            self._flush()
            self._heading_depth += 1
        elif tag in self.BLOCK:
            if tag == "br":
                self._flush()
            elif tag in {"p", "li"}:
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skips:
            if tag == self._skips[-1]:
                self._skips.pop()
            return
        if tag in self.HEADING:
            if self._heading_depth:
                self._heading_depth -= 1
            if not self._heading_depth:
                heading = _clean("".join(self._heading_buffer))[:160]
                self._heading_buffer.clear()
                if heading:
                    if self._section_names:
                        self._section_names[-1] = heading
                    else:
                        self._active_section = heading
            return
        if tag in self.BLOCK:
            self._flush()
        if self._section_levels and tag == self._section_levels[-1]:
            self._flush()
            self._section_levels.pop()
            self._section_names.pop()

    def handle_data(self, data: str) -> None:
        if self._skips:
            return
        if self._heading_depth:
            self._heading_buffer.append(data)
        else:
            self._buffer.append(data)

    def finish(self) -> list[dict[str, Any]]:
        self._flush()
        return self.paragraphs


def _decode_document(raw: bytes) -> str:
    header = raw[:256].decode("ascii", errors="ignore")
    encoding_match = re.search(r'''encoding\s*=\s*["']([A-Za-z0-9_.-]+)''', header, re.I)
    candidates = [encoding_match.group(1)] if encoding_match else []
    candidates += ["utf-8-sig", "utf-8", "euc-kr", "cp949"]
    for encoding in dict.fromkeys(candidates):
        try:
            return raw.decode(encoding)
        except (UnicodeError, LookupError):
            continue
    raise FilingRagError("원문 문자 인코딩을 안전하게 판별하지 못했습니다.")


def _zip_members(data: bytes) -> list[tuple[str, bytes]]:
    if not 0 < len(data) <= ZIP_LIMIT:
        raise FilingRagError("원문 ZIP 크기가 허용 범위를 벗어났습니다.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        try:
            root = ElementTree.fromstring(data)
            status = (root.findtext("status") or "").strip()
            if status == "020":
                raise DartLimitError("OpenDART 호출 제한(020)으로 원문 수집을 중단합니다.")
            if status:
                raise DartAPIError(f"OpenDART 원문 응답 오류({status})")
        except (ElementTree.ParseError, DefusedXmlException):
            pass
        raise FilingRagError("OpenDART 원문 응답이 유효한 ZIP이 아닙니다.")
    result: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise FilingRagError("ZIP 내부 파일 개수가 안전 제한을 초과했습니다.")
        total_size = 0
        for info in entries:
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or ":" in name or name.startswith("/")):
                raise FilingRagError("ZIP 내부 경로가 안전하지 않습니다.")
            if info.flag_bits & 1:
                raise FilingRagError("암호화된 원문 ZIP은 지원하지 않습니다.")
            if info.file_size > FILE_LIMIT or info.file_size > 250 * max(1, info.compress_size):
                raise FilingRagError("ZIP 압축 해제 크기 또는 압축 비율이 안전 제한을 초과했습니다.")
            total_size += info.file_size
            if total_size > UNCOMPRESSED_LIMIT:
                raise FilingRagError("ZIP 전체 압축 해제 크기가 안전 제한을 초과했습니다.")
            if path.suffix.lower() not in {".xml", ".xhtml", ".html", ".htm", ".txt"}:
                continue
            with archive.open(info) as stream:
                content = stream.read(FILE_LIMIT + 1)
                if len(content) > FILE_LIMIT:
                    raise FilingRagError("원문 파일 크기가 안전 제한을 초과했습니다.")
            result.append((name, content))
    if not result:
        raise FilingRagError("ZIP 내부에 검색 가능한 XML/HTML/TXT 원문이 없습니다.")
    return result


def parse_archive(data: bytes, *, rcept_no: str, corp_code: str, corp_name: str,
                  stock_code: str, year: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """네트워크·DB를 사용하지 않고 OpenDART ZIP을 검증·분할한다."""
    if not DOC_ID.fullmatch(rcept_no) or not CORP_ID.fullmatch(corp_code):
        raise FilingRagError("접수번호(14자리) 또는 기업 고유번호(8자리)가 올바르지 않습니다.")
    if not STOCK_ID.fullmatch(stock_code) or not 2015 <= year <= 2100 or not corp_name.strip():
        raise FilingRagError("종목코드·사업연도·기업명이 올바르지 않습니다.")
    source_hash = _digest(data)
    chunks: list[dict[str, Any]] = []
    read_files = 0
    for name, content in _zip_members(data):
        text = _decode_document(content)
        parser = _FilingTextParser()
        try:
            parser.feed(text)
            paragraphs = parser.finish()
        except Exception as exc:
            if isinstance(exc, FilingRagError):
                raise
            raise FilingRagError("공시 원문 파싱에 실패했습니다.") from None
        read_files += 1
        for pno, paragraph in enumerate(paragraphs, 1):
            chunk_text = paragraph["text"]
            uid = f"{rcept_no}:{source_hash}:{name}:{pno}:{chunk_text}"
            chunks.append({
                "chunk_id": _digest(uid.encode("utf-8")), "rcept_no": rcept_no,
                "corp_code": corp_code, "corp_name": corp_name, "stock_code": stock_code,
                "year": year, "file_name": name, "section_path": paragraph["section"],
                "paragraph_no": pno, "text": chunk_text, "source_sha256": source_hash,
                "source_url": SOURCE_URL.format(rcept_no), "parser_version": PARSER_VERSION,
            })
            if len(chunks) > MAX_CHUNKS:
                raise FilingRagError("전체 청크 수가 안전 제한을 초과했습니다.")
    if not chunks:
        raise FilingRagError("표를 제외한 본문 문단을 추출하지 못했습니다. 색인하지 않습니다.")
    summary = {"rcept_no": rcept_no, "corp_code": corp_code, "corp_name": corp_name,
               "stock_code": stock_code, "year": year, "source_sha256": source_hash,
               "parser_version": PARSER_VERSION, "source_url": SOURCE_URL.format(rcept_no),
               "parsed_files": read_files, "chunk_count": len(chunks), "status": "indexed",
               "tables_excluded": True}
    return chunks, summary


def save_index(data_dir: Path, raw_zip: bytes, *, rcept_no: str, corp_code: str,
               corp_name: str, stock_code: str, year: int) -> dict[str, Any]:
    """원본/색인 파일은 해시별 버전을 보존하고, 최종 manifest만 원자적으로 갱신."""
    chunks, summary = parse_archive(raw_zip, rcept_no=rcept_no, corp_code=corp_code,
                                   corp_name=corp_name, stock_code=stock_code, year=year)
    raw_path = data_dir / "raw" / "disclosure_documents" / rcept_no / (summary["source_sha256"] + ".zip")
    index_path = data_dir / "curated" / "disclosure_chunks" / rcept_no / (summary["source_sha256"] + ".jsonl")
    manifest_path = data_dir / "manifests" / "disclosure_documents" / (rcept_no + ".json")
    index_bytes = ("\n".join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in chunks) + "\n").encode("utf-8")
    _atomic_write(raw_path, raw_zip)
    _atomic_write(index_path, index_bytes)
    manifest = {**summary, "index_sha256": _digest(index_bytes),
                "indexed_at_utc": datetime.now(timezone.utc).isoformat()}
    _atomic_write(manifest_path, _json_bytes(manifest))
    return manifest


def load_manifests(data_dir: Path) -> list[dict[str, Any]]:
    folder = data_dir / "manifests" / "disclosure_documents"
    if not folder.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(item, dict) or not DOC_ID.fullmatch(str(item.get("rcept_no", "")))
                    or item["rcept_no"] != path.stem or not CORP_ID.fullmatch(str(item.get("corp_code", "")))
                    or not STOCK_ID.fullmatch(str(item.get("stock_code", "")))
                    or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("source_sha256", "")))
                    or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("index_sha256", "")))
                    or not isinstance(item.get("year"), int)):
                continue
            found.append(item)
        except (ValueError, UnicodeError, OSError, KeyError):
            continue
    return found


def _tokens(text: str) -> set[str]:
    output: set[str] = set()
    for word in TERMS.findall(text.lower()):
        if word in STOP:
            continue
        output.add(word)
        if re.fullmatch(r"[가-힣]+", word) and len(word) >= 3:
            output.update(word[n:n + 2] for n in range(len(word) - 1))
    return output


def _load_chunks(data_dir: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    path = (data_dir / "curated" / "disclosure_chunks" / manifest["rcept_no"] /
            (manifest["source_sha256"] + ".jsonl"))
    try:
        content = path.read_bytes()
        if _digest(content) != manifest["index_sha256"]:
            raise FilingRagError("공시 색인 해시가 일치하지 않습니다. 원문을 다시 색인하세요.")
        output = [json.loads(line) for line in content.decode("utf-8").splitlines() if line]
        if len(output) > MAX_CHUNKS or len(output) != manifest["chunk_count"]:
            raise FilingRagError("공시 색인 청크 수가 일치하지 않습니다.")
        if any(row.get("rcept_no") != manifest["rcept_no"] or row.get("source_sha256") != manifest["source_sha256"]
               for row in output):
            raise FilingRagError("공시 색인 출처가 일치하지 않습니다.")
        return output
    except (OSError, UnicodeError, ValueError, KeyError) as exc:
        if isinstance(exc, FilingRagError):
            raise
        raise FilingRagError("공시 색인을 읽지 못했습니다. 원문을 다시 색인하세요.") from None


def _mentioned_names(question: str, names: set[str]) -> set[str]:
    """질문에 회사명으로 쓰인 이름. '원재료'의 '원'이나 긴 이름의 일부는 제외."""
    from dart_agent.agent.financial_query import _name_at
    text = question.casefold()
    covered: list[tuple[int, int]] = []
    found: set[str] = set()
    for name in sorted((n for n in names if n and n.casefold() in text), key=len, reverse=True):
        for match in re.finditer(re.escape(name.casefold()), text):
            start, end = match.span()
            if _name_at(question, start, end) and not any(start < b and end > a for a, b in covered):
                covered.append((start, end))
                found.add(name)
    return found


def resolve_company(question: str, manifests: list[dict[str, Any]], *, year: int = 2025) -> list[dict[str, Any]]:
    """질문에 *명시된* 기업/종목코드만 사용. 임의의 기업이나 보고서를 추측하지 않는다."""
    eligible = [m for m in manifests if m["year"] == year]
    names = _mentioned_names(question, {m["corp_name"] for m in eligible})
    matches = [m for m in eligible if m["corp_name"] in names
               or re.search(r"(?<![0-9A-Za-z])" + re.escape(m["stock_code"]) + r"(?![0-9A-Za-z])", question, re.I)]
    matches = sorted(matches, key=lambda m: m["rcept_no"])
    companies = {m["corp_code"] for m in matches}
    if not companies:
        raise FilingRagError("해당 기업의 색인된 공시 원문이 없습니다. 원문 수집을 먼저 실행하세요.")
    if len(companies) > 1:
        raise FilingRagError("질문에 여러 기업이 포함됐습니다. 원문 검색은 한 번에 한 기업만 지원합니다.")
    return matches


def _snippet(text: str, terms: set[str], limit: int = 270) -> str:
    if len(text) <= limit:
        return text
    positions = [text.lower().find(term) for term in terms if len(term) >= 2 and text.lower().find(term) >= 0]
    pos = min(positions) if positions else 0
    start = max(0, pos - 65)
    start = min(start, len(text) - limit)
    return ("…" if start else "") + text[start:start + limit] + ("…" if start + limit < len(text) else "")


def search_chunks(chunks: list[dict[str, Any]], question: str, *, top_k: int = 5) -> list[dict[str, Any]]:
    """문단·섹션 제목의 토큰에 근거하는 로컬 BM25 유사 검색. 임베딩/LLM 없음."""
    if not 1 <= top_k <= 8 or not 3 <= len(question.strip()) <= 300:
        raise FilingRagError("질문 길이 또는 검색 결과 개수가 허용 범위를 벗어났습니다.")
    query = _tokens(question)
    if not query:
        raise FilingRagError("검색할 구체적인 주제를 입력하세요. 예: 주요 제품, 사업 위험, 원재료")
    if not chunks:
        return []
    docs = [_tokens(row["text"] + " " + row["section_path"]) for row in chunks]
    df = Counter(term for terms in docs for term in terms)
    length = len(chunks)
    results: list[tuple[float, dict[str, Any]]] = []
    for row, terms in zip(chunks, docs):
        overlap = query & terms
        if not overlap:
            continue
        score = sum(math.log1p((length - df[term] + .5) / (df[term] + .5)) for term in overlap)
        text = row["text"].casefold()
        section = row["section_path"].casefold()
        score += sum(1.8 for term in query if len(term) >= 2 and term in section)
        score += sum(.4 for term in query if len(term) >= 3 and term in text)
        if score <= 0:
            continue
        results.append((score, {"score": round(score, 4), "excerpt": _snippet(row["text"], query),
                                "chunk_id": row["chunk_id"], "section_path": row["section_path"],
                                "file_name": row["file_name"], "paragraph_no": row["paragraph_no"],
                                "rcept_no": row["rcept_no"], "source_url": row["source_url"],
                                "source_sha256": row["source_sha256"]}))
    results.sort(key=lambda item: (-item[0], item[1]["rcept_no"], item[1]["paragraph_no"]))
    return [item for _, item in results[:top_k]]


def search_index(data_dir: Path, question: str, *, year: int = 2025, top_k: int = 5,
                 retriever: Callable[..., tuple[list[dict[str, Any]], str]] | None = None
                 ) -> dict[str, Any]:
    """현재 색인된 원문만 검색. 재무제표 원화 수치는 답변으로 생성하지 않는다."""
    if not 2015 <= year <= 2100:
        raise FilingRagError("검색 사업연도가 올바르지 않습니다.")
    mentioned_years = {int(y) for y in re.findall(r"(?<!\d)(20\d{2})(?:년)?(?!\d)", question)}
    # 2025년 보고서에 적힌 과거 일을 묻는 질문은 허용
    if mentioned_years and year not in mentioned_years:
        raise FilingRagError(f"질문의 사업연도가 검색 기준 {year}년과 일치하지 않습니다.")
    manifests = resolve_company(question, load_manifests(data_dir), year=year)
    chunks = [row for m in manifests for row in _load_chunks(data_dir, m)]
    # 기업명·종목코드는 문서 내용 검색어가 아니라 식별 조건이다.
    search_question = re.sub(re.escape(manifests[0]["corp_name"]), " ", question, flags=re.I)
    search_question = re.sub(r"(?<![0-9A-Za-z])" + re.escape(manifests[0]["stock_code"]) +
                             r"(?![0-9A-Za-z])", " ", search_question, flags=re.I)
    if retriever is None:
        found, method = search_chunks(chunks, search_question.strip(), top_k=top_k), "lexical"
    else:
        found, method = retriever(chunks, search_question.strip(), top_k=top_k)
    company_name = manifests[0]["corp_name"]
    lines = [f"{year}년 {company_name} 사업보고서 본문 검색", "공시 원문 근거 후보 (표 수치 제외·요약 생성 없음)"]
    if retriever is not None and method == "lexical":
        lines.append("벡터 검색을 사용할 수 없어 단어 검색 결과를 표시합니다.")
    if not found:
        lines.append("검색 근거가 없습니다. 확인되지 않은 내용을 생성하지 않습니다.")
    for number, item in enumerate(found, 1):
        lines += [f"\n[{number}] {item['section_path']} · {item['file_name']} · 문단 {item['paragraph_no']}",
                  item["excerpt"], "공시: " + item["source_url"]]
    lines.append("\n주의: 자동 문단 검색 결과이며 원문 의미·최신 정정 여부를 별도 확인해야 합니다.")
    return {"question": question, "year": year, "company": company_name,
            "source_count": len(manifests), "matches": found, "answer": "\n".join(lines),
            "retrieval_method": method, "generated_summary": False}


def get_document_archive(client: DartClient, rcept_no: str) -> bytes:
    if not DOC_ID.fullmatch(rcept_no):
        raise FilingRagError("공시 접수번호는 14자리 숫자여야 합니다.")
    # DartClient의 기존 인증키 보호/HTTPS 재시도/에러 정책을 그대로 재사용.
    return client._get("document.xml", {"rcept_no": rcept_no})
