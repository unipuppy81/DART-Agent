"""공개 모드의 접근 제어: 주소 차단, 요청 제한, 쉬기 스위치, 응답 정리."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import time
from collections import deque
from pathlib import Path
from typing import Callable

import requests
from dotenv import load_dotenv

from dart_agent.agent.local_llm_financial import _local_endpoint, _local_model
from dart_agent.disclosures.vector_search import SEARCH_MODEL

logger = logging.getLogger(__name__)

PAGE, CHAT, CATALOG = "/", "/api/v1/financial-chat", "/api/v1/company-catalog"
ALLOWED = {("GET", PAGE), ("POST", CHAT), ("GET", CATALOG)}
PAUSE_FILE = Path(__file__).resolve().parents[2] / "data" / "public_paused"

# (횟수, 초)
CHAT_LIMITS = ((10, 60), (60, 3600))
TOTAL_LIMITS = ((300, 3600),)
VIEW_LIMITS = ((60, 60),)
MAX_BODY = 8 * 1024
BODY_SECONDS = 10
MAX_CHATS = 2
WAIT_SECONDS = 20

ANSWER_FIELDS = ("answer", "route", "route_name", "session_id", "resolved_question", "context_applied")
INTERNAL_WORDS = ("scripts/", "scripts\\", "DART_", "Ollama", "ollama", ".env")

PAUSED = "지금은 잠시 쉬는 중입니다. 나중에 다시 와 주세요."
BUSY = "지금 이용자가 많습니다. 잠시 뒤에 다시 물어봐 주세요."
TOO_MANY = "질문이 너무 잦습니다. {seconds}초 뒤에 다시 물어봐 주세요."
CLOSED = "이용량이 많아 잠시 답할 수 없습니다. 나중에 다시 와 주세요."
BAD_REQUEST = "요청 형식이 올바르지 않습니다. 질문은 3~300자로 적어 주세요."
UNAVAILABLE = "지금은 답할 수 없습니다. 잠시 뒤에 다시 시도해 주세요."
NOT_FOUND = "없는 주소입니다."


def is_public() -> bool:
    """잘못 적은 값도 공개로 보아 제한을 적용."""
    return os.getenv("DART_PUBLIC_MODE", "").strip().lower() not in ("", "0", "false", "off", "no")


class RateLimiter:
    """최근 요청 시각으로 횟수를 제한."""

    def __init__(self, limits: tuple[tuple[int, int], ...], *, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000) -> None:
        self._limits, self._clock, self._max_keys = limits, clock, max_keys
        self._longest = max(seconds for _, seconds in limits)
        self._hits: dict[str, deque[float]] = {}

    def wait(self, key: str) -> int:
        """더 기다려야 하는 초. 0이면 허용."""
        now, hits = self._clock(), self._hits.get(key, ())
        waits = [0.0]
        for count, seconds in self._limits:
            recent = [t for t in hits if now - t < seconds]
            if len(recent) >= count:
                waits.append(recent[-count] + seconds - now)
        return math.ceil(max(waits))

    def record(self, key: str) -> None:
        now = self._clock()
        if key not in self._hits and len(self._hits) >= self._max_keys:
            self._hits = {k: h for k, h in self._hits.items() if now - h[-1] < self._longest}
            if len(self._hits) >= self._max_keys:
                self._hits.pop(next(iter(self._hits)))
        hits = self._hits.setdefault(key, deque(maxlen=max(count for count, _ in self._limits)))
        hits.append(now)


def visitor(scope: dict) -> str:
    """접속자 구분값. IPv6는 /64 단위로 묶음."""
    host = (scope.get("client") or ("unknown",))[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def clean_chat(raw: bytes) -> bytes | None:
    """질문과 대화 식별자만 남기고 자동 선택 방식으로 고정. 허용하지 않는 요청은 None."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(body, dict) or body.get("mode", "auto") != "auto":
        return None
    kept = {key: body[key] for key in ("question", "session_id") if key in body}
    return json.dumps({**kept, "mode": "auto"}).encode()


def clean_response(path: str, status: int, raw: bytes) -> dict:
    """화면에 필요한 값만 남기고 내부 정보가 든 오류 문구를 교체."""
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    if status == 200:
        return {key: body[key] for key in ANSWER_FIELDS if key in body} if path == CHAT else body
    detail = body.get("detail")
    if status >= 500:
        detail = UNAVAILABLE
    elif not isinstance(detail, str):
        detail = BAD_REQUEST
    elif any(word in detail for word in INTERNAL_WORDS):
        detail = UNAVAILABLE
    session = body.get("session_id")
    return {"detail": detail, **({"session_id": session} if isinstance(session, str) else {})}


def unload_models() -> None:
    """챗봇이 쓰는 모델을 그래픽 메모리에서 내림."""
    endpoint = _local_endpoint(None)
    loaded = {m["name"] for m in requests.get(f"{endpoint}/api/ps", timeout=(3, 10)).json().get("models") or []}
    for name, path, empty in ((_local_model(None), "generate", {}), (SEARCH_MODEL, "embed", {"input": ""})):
        if name in loaded or f"{name}:latest" in loaded:
            requests.post(f"{endpoint}/api/{path}", json={"model": name, "keep_alive": 0, **empty},
                          timeout=(3, 60)).raise_for_status()


class PublicAccess:
    """공개 서버 앞단에서 요청을 거르고 응답을 정리."""

    def __init__(self, app, *, clock: Callable[[], float] = time.monotonic, pause_file: Path = PAUSE_FILE,
                 wait_seconds: float = WAIT_SECONDS, unload: Callable[[], None] = unload_models) -> None:
        self.app, self._pause_file, self._wait_seconds, self._unload = app, pause_file, wait_seconds, unload
        self._chats = RateLimiter(CHAT_LIMITS, clock=clock)
        self._total = RateLimiter(TOTAL_LIMITS, clock=clock)
        self._views = RateLimiter(VIEW_LIMITS, clock=clock)
        self._slots = asyncio.Semaphore(MAX_CHATS)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        path = scope["path"]
        if (scope["method"], path) not in ALLOWED:
            return await self._reply(send, 404, {"detail": NOT_FOUND})
        key = visitor(scope)
        if path != CHAT:
            if seconds := self._views.wait(key):
                return await self._reply(send, 429, {"detail": TOO_MANY.format(seconds=seconds)}, retry=seconds)
            self._views.record(key)
            return await self._forward(scope, b"", send)
        if self._pause_file.exists():
            return await self._reply(send, 503, {"detail": PAUSED})
        if seconds := self._chats.wait(key):
            return await self._reply(send, 429, {"detail": TOO_MANY.format(seconds=seconds)}, retry=seconds)
        if seconds := self._total.wait(""):
            return await self._reply(send, 503, {"detail": CLOSED}, retry=seconds)
        self._chats.record(key)
        raw = await self._read(receive)
        if raw is None:
            return await self._reply(send, 413, {"detail": BAD_REQUEST})
        body = clean_chat(raw)
        if body is None:
            return await self._reply(send, 400, {"detail": BAD_REQUEST})
        self._total.record("")
        await self._chat(scope, body, send)

    async def _chat(self, scope, body: bytes, send) -> None:
        """동시에 처리하는 질문 수를 제한."""
        try:
            await asyncio.wait_for(self._slots.acquire(), self._wait_seconds)
        except asyncio.TimeoutError:
            return await self._reply(send, 503, {"detail": BUSY})
        try:
            if self._pause_file.exists():
                return await self._reply(send, 503, {"detail": PAUSED})
            await self._forward(scope, body, send)
        finally:
            self._slots.release()
            # 답하는 사이 쉬기를 켰으면 다시 올라온 모델을 내림
            if self._pause_file.exists():
                try:
                    await asyncio.to_thread(self._unload)
                except (requests.RequestException, ValueError):
                    logger.warning("모델을 내리지 못했습니다.")

    async def _read(self, receive) -> bytes | None:
        """크기와 시간을 넘긴 본문은 None."""
        async def collect() -> bytes | None:
            raw = b""
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    return None
                raw += message.get("body", b"")
                if len(raw) > MAX_BODY:
                    return None
                if not message.get("more_body"):
                    return raw
        try:
            return await asyncio.wait_for(collect(), BODY_SECONDS)
        except asyncio.TimeoutError:
            return None

    async def _forward(self, scope, body: bytes, send) -> None:
        """앱의 응답을 모아 정리한 뒤 전달."""
        sent, status, headers, parts = False, 500, [], []

        async def receive() -> dict:
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def capture(message) -> None:
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], message.get("headers", [])
            elif message["type"] == "http.response.body":
                parts.append(message.get("body", b""))

        try:
            await self.app(scope, receive, capture)
        except Exception:
            logger.exception("요청 처리 실패")
            return await self._reply(send, 500, {"detail": UNAVAILABLE})
        raw = b"".join(parts)
        if scope["path"] == PAGE and status == 200:
            kind = dict(headers).get(b"content-type", b"text/html; charset=utf-8")
            return await self._write(send, status, raw, kind)
        await self._reply(send, status, clean_response(scope["path"], status, raw))

    async def _reply(self, send, status: int, body: dict, *, retry: int = 0) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        await self._write(send, status, raw, b"application/json; charset=utf-8", retry=retry)

    async def _write(self, send, status: int, raw: bytes, kind: bytes, *, retry: int = 0) -> None:
        headers = [(b"content-type", kind), (b"content-length", str(len(raw)).encode()),
                   (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                   (b"x-frame-options", b"DENY"), (b"referrer-policy", b"no-referrer")]
        if retry:
            headers.append((b"retry-after", str(retry).encode()))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": raw})


_CAN_WRITE = """
SELECT r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
    OR pg_has_role(current_user, 'pg_execute_server_program', 'MEMBER')
    OR pg_has_role(current_user, 'pg_write_server_files', 'MEMBER')
    OR pg_has_role(current_user, 'pg_read_server_files', 'MEMBER')
    OR EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg\\_%' AND has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE'))
FROM pg_roles r WHERE r.rolname = current_user
"""


def check_database(url: str) -> None:
    """읽기만 할 수 있는 DB 계정인지 확인."""
    import psycopg
    try:
        with psycopg.connect(url, connect_timeout=8) as connection:
            connection.read_only = True
            row = connection.execute(_CAN_WRITE).fetchone()
    except psycopg.Error as exc:
        raise ConnectionError(f"공개용 DB 계정으로 접속하지 못했습니다. ({type(exc).__name__})") from None
    if row is None or row[0]:
        raise RuntimeError("공개용 DB 계정에 읽기 외의 권한이 있습니다. 읽기 전용 계정을 쓰세요.")


def _database_url() -> str:
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    url = os.getenv("DART_PUBLIC_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("공개 모드에는 읽기 전용 계정의 DART_PUBLIC_DATABASE_URL이 필요합니다.")
    return url


def wait_for_database(*, attempts: int = 40, seconds: float = 15) -> None:
    """PC를 켠 직후처럼 DB가 늦게 열릴 때 기다림."""
    url = _database_url()
    for left in range(attempts - 1, -1, -1):
        try:
            return check_database(url)
        except ConnectionError:
            if not left:
                raise
            time.sleep(seconds)


def install(app) -> None:
    """읽기 전용 DB 계정을 확인한 뒤 공개용 제한을 적용."""
    url = _database_url()
    check_database(url)
    os.environ["DART_DATABASE_URL"] = url
    app.add_middleware(PublicAccess)


def pause() -> None:
    """새 질문을 막고 모델을 내림."""
    PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.touch()
    unload_models()


def resume() -> None:
    PAUSE_FILE.unlink(missing_ok=True)
