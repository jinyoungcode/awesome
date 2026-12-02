"""웹소켓 래퍼 — `websockets` 패키지는 이 파일에서만 import 한다(총괄 결정 11/30, AST 테스트로 강제).

- 버전·해시 고정: requirements-intraday.txt (websockets==13.1, pip --require-hashes)
- 동기 클라이언트(websockets.sync.client)를 쓴다. 13.1 의 동기 클라이언트는 자동 ping 옵션이 없으므로, 연결 유지는
  KIS 가 보내는 PINGPONG 메시지를 그대로 돌려보내는 방식(feed.py)으로 하고, 끊김은 recv 오류·무수신 시간으로 판정한다.
- 재접속·DATA_STALE 판정은 호출하는 쪽(feed.py)이 맡는다.
"""

from __future__ import annotations

MAX_FRAME_BYTES = 2 ** 20
OPEN_TIMEOUT_SEC = 10
CLOSE_TIMEOUT_SEC = 5


class WsUnavailable(RuntimeError):
    """websockets 미설치 — requirements-intraday.txt 로 설치 안내."""


class WsClosed(ConnectionError):
    """연결 끊김(정상 종료 포함)."""


class WsConnection:
    def __init__(self, conn) -> None:
        self._c = conn

    def send(self, text: str) -> None:
        try:
            self._c.send(text)
        except Exception as e:  # noqa: BLE001 — 끊김을 한 가지 예외로 통일
            raise WsClosed(str(e)) from e

    def recv(self, timeout: float) -> str | None:
        """timeout 초 안에 메시지가 없으면 None. 끊기면 WsClosed."""
        try:
            msg = self._c.recv(timeout=timeout)
        except TimeoutError:
            return None
        except Exception as e:  # noqa: BLE001
            raise WsClosed(str(e)) from e
        return msg.decode("utf-8", "replace") if isinstance(msg, bytes) else msg

    def close(self) -> None:
        try:
            self._c.close()
        except Exception:  # noqa: BLE001
            pass


def connect(uri: str) -> WsConnection:
    try:
        from websockets.sync.client import connect as _connect
    except ImportError as e:
        raise WsUnavailable("websockets 가 설치돼 있지 않습니다 — "
                            ".\\.venv\\Scripts\\python.exe -m pip install --require-hashes -r requirements-intraday.txt") from e
    try:
        return WsConnection(_connect(uri, open_timeout=OPEN_TIMEOUT_SEC, close_timeout=CLOSE_TIMEOUT_SEC,
                                     max_size=MAX_FRAME_BYTES))
    except Exception as e:  # noqa: BLE001
        raise WsClosed(f"웹소켓 접속 실패: {e}") from e
