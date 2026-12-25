"""127.0.0.1 전용 DART 재무 채팅 서버 실행과 공개 모드의 쉬기 전환."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# 외부 연결이 제한 없는 로컬 서버를 가리키지 않도록 포트를 나눔
LOCAL_PORT, PUBLIC_PORT = 8000, 8010
LOG = ROOT / "data" / "public_server.log"


def switch(paused: bool) -> None:
    """공개 서버가 새 질문을 받을지 전환."""
    import requests
    from apps.api import public_access
    if not paused:
        public_access.resume()
        print("다시 질문을 받습니다.")
        return
    try:
        public_access.pause()
        print("쉬는 중입니다. 새 질문을 막고 모델을 내렸습니다.")
    except (requests.RequestException, ValueError):
        print("쉬는 중입니다. 새 질문은 막았지만 Ollama에 연결하지 못해 모델은 내리지 못했습니다.")


def prepare_public() -> None:
    """공개 모드를 켜고 DB가 열릴 때까지 기다림."""
    os.environ["DART_PUBLIC_MODE"] = "1"
    if sys.stderr is None:
        # 창 없이 실행하면 출력할 곳이 없어 파일에 기록
        sys.stdout = sys.stderr = LOG.open("a", encoding="utf-8", buffering=1)
    from apps.api.public_access import wait_for_database
    wait_for_database()


def main() -> None:
    parser = argparse.ArgumentParser(description="DART 재무 채팅 서버")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--public", action="store_true", help=f"공개용 제한을 적용해 {PUBLIC_PORT} 포트로 실행")
    group.add_argument("--pause", action="store_true", help="공개 서버의 새 질문을 막고 모델을 내림")
    group.add_argument("--resume", action="store_true", help="다시 질문을 받음")
    args = parser.parse_args()
    if args.pause or args.resume:
        return switch(args.pause)
    from apps.api.public_access import is_public
    public = args.public or is_public()
    if public:
        prepare_public()
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit('웹 서버 의존성 필요: python -m pip install "fastapi>=0.110,<1" "uvicorn>=0.29,<1"') from exc
    uvicorn.run("apps.api.financial_app:app", host="127.0.0.1", port=PUBLIC_PORT if public else LOCAL_PORT,
                reload=False, access_log=False)


if __name__ == "__main__":
    main()
