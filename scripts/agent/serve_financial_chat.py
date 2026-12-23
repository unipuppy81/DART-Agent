"""127.0.0.1 전용 DART 재무 채팅 서버 실행."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> None:
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit('웹 서버 의존성 필요: python -m pip install "fastapi>=0.110,<1" "uvicorn>=0.29,<1"') from exc
    uvicorn.run("apps.api.financial_app:app", host="127.0.0.1", port=8000,
                reload=False, access_log=False)


if __name__ == "__main__":
    main()
