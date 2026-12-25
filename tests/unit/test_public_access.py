"""공개 모드의 접근 제어 테스트. DB와 모델은 쓰지 않음."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from apps.api import public_access as module
from apps.api.public_access import CATALOG, CHAT, PublicAccess, RateLimiter, clean_chat, clean_response, visitor


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class App:
    """받은 본문을 기록하고 정해진 응답을 돌려주는 가짜 앱."""

    def __init__(self, status=200, body=None, *, delay=0.0, error=None):
        self.status, self.delay, self.error = status, delay, error
        self.body = body if body is not None else {"answer": "답", "route": "financial", "facts": [{"source_sha256": "비밀"}]}
        self.seen, self.running, self.most = [], 0, 0

    async def __call__(self, scope, receive, send):
        self.running += 1
        self.most = max(self.most, self.running)
        self.seen.append((await receive())["body"])
        await asyncio.sleep(self.delay)
        self.running -= 1
        if self.error:
            raise self.error
        await send({"type": "http.response.start", "status": self.status, "headers": []})
        await send({"type": "http.response.body", "body": json.dumps(self.body).encode()})


async def call(access, path=CHAT, method="POST", body=b'{"question": "\xea\xb0\x80\xeb\x82\x98\xeb\x8b\xa4"}', client="1.2.3.4"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    await access({"type": "http", "method": method, "path": path, "client": (client, 1)}, receive, send)
    raw = sent[1]["body"]
    return sent[0]["status"], json.loads(raw) if raw[:1] == b"{" else raw, dict(sent[0]["headers"])


def make(app, tmp_path, **options):
    options.setdefault("unload", lambda: None)
    return PublicAccess(app, pause_file=tmp_path / "paused", clock=options.pop("clock", Clock()), **options)


def run(*args, **options):
    return asyncio.run(call(*args, **options))


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/v1/financial-ask"), ("POST", "/api/v1/integrated-analysis"), ("POST", "/api/v1/filing-search"),
    ("GET", "/openapi.json"), ("GET", "/docs"), ("GET", CHAT), ("OPTIONS", CHAT), ("GET", CHAT + "/"), ("POST", "/"),
])
def test_other_addresses_are_hidden(tmp_path, method, path):
    app = App()
    assert run(make(app, tmp_path), path, method)[0] == 404
    assert app.seen == []


def test_allowed_addresses_reach_the_app(tmp_path):
    access = make(App(), tmp_path)
    assert run(access, "/", "GET")[0] == 200
    assert run(access, CATALOG, "GET")[0] == 200
    assert run(access)[0] == 200


def test_websocket_is_closed(tmp_path):
    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(make(App(), tmp_path)({"type": "websocket", "path": "/"}, None, send))
    assert sent[0]["type"] == "websocket.close"


def test_chat_keeps_only_question_and_session():
    body = {"question": "질문", "session_id": "abc", "mode": "auto", "as_of": "20200101", "default_year": 2015}
    assert json.loads(clean_chat(json.dumps(body).encode())) == {"question": "질문", "session_id": "abc", "mode": "auto"}
    assert json.loads(clean_chat(b'{"question": "q"}'))["mode"] == "auto"


@pytest.mark.parametrize("raw", [b"", b"[]", b"{", b'{"question": "q", "mode": "analysis"}',
                                 b'{"question": "q", "mode": "local"}', b"[" * 8000, b"\xff\xfe\x00"])
def test_bad_requests_are_refused(tmp_path, raw):
    app = App()
    assert run(make(app, tmp_path), body=raw)[0] == 400
    assert app.seen == []


def test_large_body_is_refused(tmp_path):
    app = App()
    assert run(make(app, tmp_path), body=b"x" * (module.MAX_BODY + 1))[0] == 413
    assert app.seen == []


def test_answer_hides_internal_fields(tmp_path):
    assert run(make(App(), tmp_path))[1] == {"answer": "답", "route": "financial"}


@pytest.mark.parametrize("status, detail, expected", [
    (400, "투자 추천은 답하지 않습니다.", "투자 추천은 답하지 않습니다."),
    (400, "'DB하이텍 주식'은(는) 이해하지 못해 답하지 않았습니다.", "'DB하이텍 주식'은(는) 이해하지 못해 답하지 않았습니다."),
    (400, "색인이 없습니다. scripts/processing/build.py를 실행하세요.", module.UNAVAILABLE),
    (503, "DB 연결 설정이 없습니다. DART_DATABASE_URL을 설정하세요.", module.UNAVAILABLE),
    (422, [{"input": "입력값"}], module.BAD_REQUEST),
])
def test_error_messages(status, detail, expected):
    raw = json.dumps({"detail": detail, "session_id": "abc"}).encode()
    assert clean_response(CHAT, status, raw) == {"detail": expected, "session_id": "abc"}


def test_crash_is_not_exposed(tmp_path):
    status, body, _ = run(make(App(error=RuntimeError("C:/비밀/경로")), tmp_path))
    assert (status, body) == (500, {"detail": module.UNAVAILABLE})


def test_visitor_limit_and_recovery(tmp_path):
    clock, app = Clock(), App()
    access = make(app, tmp_path, clock=clock)
    count = module.CHAT_LIMITS[0][0]
    assert [run(access)[0] for _ in range(count + 1)] == [200] * count + [429]
    assert run(access)[2][b"retry-after"] == b"60"
    assert run(access, client="5.6.7.8")[0] == 200
    clock.now += 60
    assert run(access)[0] == 200


def test_total_limit(tmp_path):
    access, most = make(App(), tmp_path), module.TOTAL_LIMITS[0][0]
    codes = [run(access, client=f"10.0.{i // 250}.{i % 250}")[0] for i in range(most + 1)]
    assert codes == [200] * most + [503]


def test_hour_limit():
    clock = Clock()
    limiter = RateLimiter(((10, 60), (60, 3600)), clock=clock)
    for _ in range(60):
        assert limiter.wait("a") == 0
        limiter.record("a")
        clock.now += 10
    assert limiter.wait("a") == 3000


def test_limiter_forgets_old_visitors():
    limiter = RateLimiter(((1, 60),), clock=Clock(), max_keys=3)
    for name in "abcde":
        limiter.record(name)
    assert len(limiter._hits) == 3 and limiter.wait("e") == 60


def test_visitor_groups_ipv6():
    assert visitor({"client": ("2001:db8::1", 1)}) == visitor({"client": ("2001:db8::ffff", 1)})
    assert visitor({"client": ("2001:db8:0:1::1", 1)}) != visitor({"client": ("2001:db8::1", 1)})
    assert visitor({"client": ("::ffff:1.2.3.4", 1)}) == "1.2.3.4"
    assert visitor({}) == "unknown"


def test_only_two_questions_at_once(tmp_path):
    app = App(delay=0.05)

    async def many():
        access = make(app, tmp_path)
        return await asyncio.gather(*(call(access, client=f"1.1.1.{i}") for i in range(6)))

    assert [r[0] for r in asyncio.run(many())] == [200] * 6
    assert app.most == module.MAX_CHATS


def test_long_wait_is_refused(tmp_path):
    async def many():
        access = make(App(delay=0.3), tmp_path, wait_seconds=0.05)
        return await asyncio.gather(*(call(access, client=f"1.1.1.{i}") for i in range(3)))

    results = asyncio.run(many())
    assert sorted(r[0] for r in results) == [200, 200, 503]
    assert results[2][1] == {"detail": module.BUSY}


def test_pause_blocks_questions_but_not_the_page(tmp_path):
    app = App()
    access = make(app, tmp_path)
    (tmp_path / "paused").touch()
    assert run(access)[:2] == (503, {"detail": module.PAUSED})
    assert run(access, "/", "GET")[0] == 200
    (tmp_path / "paused").unlink()
    assert run(access)[0] == 200


def test_pause_during_an_answer_unloads_the_model(tmp_path):
    unloaded = []

    async def scenario():
        access = make(App(delay=0.1), tmp_path, unload=lambda: unloaded.append(1))
        task = asyncio.create_task(call(access))
        await asyncio.sleep(0.03)
        (tmp_path / "paused").touch()
        return await task

    assert asyncio.run(scenario())[0] == 200
    assert unloaded == [1]


def test_unload_only_our_models(monkeypatch):
    posted = []
    models = [{"name": "qwen3:4b-instruct"}, {"name": "bge-m3:latest"}, {"name": "other:latest"}]
    monkeypatch.delenv("DART_OLLAMA_MODEL", raising=False)
    monkeypatch.setattr(module.requests, "get", lambda *a, **k: SimpleNamespace(json=lambda: {"models": models}))
    monkeypatch.setattr(module.requests, "post", lambda url, json, timeout: posted.append((json["model"], json["keep_alive"]))
                        or SimpleNamespace(raise_for_status=lambda: None))
    module.unload_models()
    assert posted == [("qwen3:4b-instruct", 0), ("bge-m3", 0)]


@pytest.mark.parametrize("value, public", [("1", True), ("true", True), ("yes", True), ("오타", True),
                                           ("", False), ("0", False), ("False", False), ("off", False)])
def test_public_mode_value(monkeypatch, value, public):
    monkeypatch.setenv("DART_PUBLIC_MODE", value)
    assert module.is_public() is public


def test_install_needs_a_separate_database_account(monkeypatch):
    monkeypatch.setattr(module, "load_dotenv", lambda **kwargs: None)
    monkeypatch.delenv("DART_PUBLIC_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DART_PUBLIC_DATABASE_URL"):
        module.install(None)


def test_waits_until_the_database_opens(monkeypatch):
    monkeypatch.setattr(module, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("DART_PUBLIC_DATABASE_URL", "postgresql://reader")
    answers = [ConnectionError("닫힘"), ConnectionError("닫힘"), None]

    def check(url):
        if error := answers.pop(0):
            raise error
    monkeypatch.setattr(module, "check_database", check)
    module.wait_for_database(attempts=3, seconds=0)
    assert answers == []


@pytest.mark.parametrize("error, tried", [(ConnectionError("닫힘"), 2), (RuntimeError("읽기 외의 권한"), 1)])
def test_waiting_stops_on_repeated_or_permission_errors(monkeypatch, error, tried):
    monkeypatch.setattr(module, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("DART_PUBLIC_DATABASE_URL", "postgresql://reader")
    calls = []

    def check(url):
        calls.append(url)
        raise error
    monkeypatch.setattr(module, "check_database", check)
    with pytest.raises(type(error)):
        module.wait_for_database(attempts=2, seconds=0)
    assert len(calls) == tried


@pytest.mark.parametrize("options, port, public", [([], 8000, None), (["--public"], 8010, "1")])
def test_public_server_uses_its_own_port(monkeypatch, options, port, public):
    from scripts.agent import serve_financial_chat as serve
    started = []
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=lambda *a, **k: started.append(k)))
    monkeypatch.setattr(module, "wait_for_database", lambda: None)
    monkeypatch.setenv("DART_PUBLIC_MODE", "")
    monkeypatch.setattr(sys, "argv", ["serve", *options])
    serve.main()
    assert (started[0]["host"], started[0]["port"]) == ("127.0.0.1", port)
    assert (module.os.environ["DART_PUBLIC_MODE"] or None) == public


@pytest.mark.parametrize("can_write", [True, False])
def test_install_checks_the_account(monkeypatch, can_write):
    class Connection:
        read_only = False
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql): return SimpleNamespace(fetchone=lambda: (can_write,))
    added = []
    app = SimpleNamespace(add_middleware=added.append)
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *a, **k: Connection(), Error=OSError))
    monkeypatch.setattr(module, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("DART_PUBLIC_DATABASE_URL", "postgresql://reader")
    monkeypatch.setenv("DART_DATABASE_URL", "postgresql://admin")
    if can_write:
        with pytest.raises(RuntimeError, match="읽기 외의 권한"):
            module.install(app)
        assert added == [] and module.os.environ["DART_DATABASE_URL"] == "postgresql://admin"
    else:
        module.install(app)
        assert added == [PublicAccess] and module.os.environ["DART_DATABASE_URL"] == "postgresql://reader"
