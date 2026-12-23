"""Ollama 로컬 LLM을 통한 재무 질의 해석."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urlsplit

from dart_agent.agent.financial_query import (
    FinancialRepository, QueryError, answer_question, answer_cross_basis_question, has_both_financial_bases,
)
from dart_agent.agent.llm_financial import (
    LLMServiceError, PROMPT, SCHEMA, UNSUPPORTED, validate_plan,
    reject_ambiguous_metric_question,
)


OLLAMA_MODEL_DEFAULT = "qwen3:4b-instruct"
OLLAMA_URL_DEFAULT = "http://127.0.0.1:11434"
_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,100}\Z")


def _local_endpoint(base_url: str | None) -> str:
    """원격 서버 접속을 차단하고 로컬 주소만 허용."""

    raw = (base_url or os.getenv("DART_OLLAMA_URL") or OLLAMA_URL_DEFAULT).strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise LLMServiceError("Ollama 주소 또는 포트 형식이 잘못됐습니다.") from exc
    if (parts.scheme != "http" or parts.hostname not in _ALLOWED_HOSTS
            or port is None or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise LLMServiceError("로컬 Ollama 주소만 허용합니다. 예: http://127.0.0.1:11434")
    return f"http://[{parts.hostname}]:{port}" if parts.hostname == "::1" else f"http://{parts.hostname}:{port}"


def _local_model(model: str | None) -> str:
    """설치된 로컬 모델 이름만 지원."""

    name = (model or os.getenv("DART_OLLAMA_MODEL") or OLLAMA_MODEL_DEFAULT).strip()
    if not _MODEL_PATTERN.fullmatch(name) or re.search(r"(?:^|[:/_-])cloud(?:$|[:/_-])", name, re.I):
        raise LLMServiceError("로컬 Ollama 모델 이름이 올바르지 않습니다.")
    return name


def check_local_model(*, model: str | None = None, base_url: str | None = None,
                      transport_get: Callable[..., Any] | None = None) -> tuple[str, str]:
    """서버와 로컬 모델 설치를 사전 확인."""

    endpoint = _local_endpoint(base_url)
    name = _local_model(model)
    if transport_get is None:
        import requests
        transport_get = requests.get
    try:
        response = transport_get(f"{endpoint}/api/tags", timeout=(3, 10))
        response.raise_for_status()
        body = response.json()
    except Exception as exc:
        raise LLMServiceError("Ollama 서버에 연결할 수 없습니다. Ollama를 실행하고 http://127.0.0.1:11434 연결을 확인하세요.") from exc
    if not isinstance(body, dict) or not isinstance(body.get("models"), list):
        raise LLMServiceError("Ollama 설치 모델 목록 응답이 올바르지 않습니다.")
    installed = {str(item.get("name", item.get("model", "")))
                 for item in body["models"] if isinstance(item, dict)}
    if name not in installed and not (name.endswith(":latest") and name[:-7] in installed):
        raise LLMServiceError(f"로컬 모델 '{name}'이(가) 설치되지 않았습니다. 'ollama pull {name}'을 실행하세요.")
    return endpoint, name


def request_local_structured_plan(
    question: str, default_year: int, *, model: str | None = None,
    base_url: str | None = None, transport_post: Callable[..., Any] | None = None,
    transport_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """로컬 Ollama JSON 스키마 응답에서 질의 조건만 추출."""

    endpoint, name = check_local_model(model=model, base_url=base_url,
                                      transport_get=transport_get)
    if transport_post is None:
        import requests
        transport_post = requests.post
    payload = {
        "model": name,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": f"기본 사업연도: {default_year}\n질문: {question}"},
        ],
        "format": SCHEMA,
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": 512},
        "keep_alive": "5m",
    }
    try:
        response = transport_post(f"{endpoint}/api/chat", json=payload, timeout=(3, 180))
        status = getattr(response, "status_code", 200)
        if status == 404:
            raise LLMServiceError(f"모델 '{name}'을 찾을 수 없습니다. 'ollama pull {name}'을 실행하세요.")
        response.raise_for_status()
        body = response.json()
    except LLMServiceError:
        raise
    except Exception as exc:
        raise LLMServiceError("로컬 LLM 호출에 실패했습니다. Ollama 실행 상태와 PC 메모리를 확인하세요.") from exc
    if not isinstance(body, dict) or body.get("done") is not True or body.get("done_reason") == "length":
        raise LLMServiceError("Ollama의 응답이 완료되지 않았습니다.")
    message = body.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise LLMServiceError("로컬 LLM이 질문 해석 결과를 반환하지 않았습니다.")
    try:
        plan = json.loads(content)
    except ValueError as exc:
        raise LLMServiceError("로컬 LLM의 JSON 응답을 읽을 수 없습니다.") from exc
    if not isinstance(plan, dict):
        raise LLMServiceError("로컬 LLM 응답 형식이 잘못됐습니다.")
    return plan


def answer_with_local_llm(
    repository: FinancialRepository, question: str, *,
    as_of: str = "20261221", default_year: int = 2025,
    model: str | None = None, base_url: str | None = None,
    transport_post: Callable[..., Any] | None = None,
    transport_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """로컬 LLM 해석 후 검증된 SQL 도구만 사용."""

    if not 3 <= len(question.strip()) <= 300:
        raise QueryError("질문은 3~300자 사이여야 합니다.")
    if UNSUPPORTED.search(question):
        raise QueryError("지원 범위 밖의 질문입니다.")
    reject_ambiguous_metric_question(question)
    if has_both_financial_bases(question):
        result = answer_cross_basis_question(repository, question, as_of=as_of, default_year=default_year)
        result["interpreter"] = "deterministic_cross_basis"
        return result
    # Local explicit-metric fast path: validated deterministic query.
    # 원본 질문에 지표가 명시된 경우 추측이 필요 없으므로 Ollama 호출을 생략한다.
    # 의도적으로 주입한 transport나 model은 기존 테스트/호출 동작을 유지한다.
    if transport_post is None and transport_get is None and model is None:
        from dart_agent.agent.financial_query import ALIASES
        if any(alias in question for alias in ALIASES):
            result = answer_question(repository, question, as_of=as_of,
                                     default_year=default_year)
            result["interpreter"] = "deterministic_fast_path"
            return result
    try:
        base = datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError as exc:
        raise QueryError("기준일은 YYYYMMDD 형식이어야 합니다.") from exc
    roster = repository.list_companies(base)
    plan = request_local_structured_plan(
        question, default_year, model=model, base_url=base_url,
        transport_post=transport_post, transport_get=transport_get,
    )
    request = validate_plan(question, plan, roster, as_of=as_of,
                            default_year=default_year)
    result = answer_question(repository, question, as_of=as_of,
                             default_year=default_year, request_override=request)
    result["interpreter"] = "ollama_validated"
    result["llm_model"] = _local_model(model)
    return result
