"""데이터 해시 계산"""

import hashlib


def sha256(content: bytes) -> str:
    """SHA-256 해시 계산"""

    return hashlib.sha256(content).hexdigest()


