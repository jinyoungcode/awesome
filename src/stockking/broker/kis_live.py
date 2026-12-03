"""KIS 실계좌 클라이언트 — D-049 2단계(D-057). 현재 범위: **읽기 전용**(잔고·예수금 조회 1회, 시세 1회).

- live 프로필(STOCKKING_ACCOUNT=live) 프로세스에서만 생성. 키는 %APPDATA%\\stockking\\live\\secrets.env 의 KIS_LIVE_* 만.
- 허용 목록(경로, TR) 밖의 요청은 **전송 전에 거부** — 주문·정정·취소 TR 은 목록에 없다.
- 주문 메서드는 LIVE_TRADING_APPROVED 와 상관없이 이 클래스에서 항상 거부(주문 경로는 L_TECH 승인 범위에서 따로).
- is_paper=False → OrderRouter 도 연결을 거부(LIVE 승인 전).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from ..config import AccountProfileMismatch, Secret, account_profile, require_secret
from .kis import TR_PRICE, KisPaperClient

KIS_LIVE_BASE_URL = "https://openapi.koreainvestment.com:9443"
TR_LIVE_BALANCE = "TTTC8434R"          # 실전 주식잔고조회 (조회 전용)
READ_ONLY_ALLOWED = {
    ("POST", "/oauth2/tokenP", ""),
    ("GET", "/uapi/domestic-stock/v1/trading/inquire-balance", TR_LIVE_BALANCE),
    ("GET", "/uapi/domestic-stock/v1/quotations/inquire-price", TR_PRICE),
}


# 원장(잔고·주문) TR — 12/3 실측: 토큰 발급 직후 잔고 조회가 EGW00215(원장 초당 거래건수 초과)로 2회 실패
LEDGER_TRS = {TR_LIVE_BALANCE}
LEDGER_MIN_INTERVAL_SEC = 1.0          # 원장 TR 은 직전 호출(토큰 포함)과 최소 1초 간격
RATE_LIMIT_CODES = {"EGW00215", "EGW00201"}
READ_RETRY_BACKOFF_SEC = (1.0, 2.0, 4.0, 8.0)   # 조회 TR 만 재시도(주문 TR 은 절대 자동 재전송 안 함)


class LiveRequestRefused(PermissionError):
    """읽기 전용 실계좌 클라이언트가 허용 목록 밖 요청(주문 등)을 전송 전에 거부."""


@dataclass
class KisLiveCredentials:
    app_key: Secret
    app_secret: Secret
    account_no: str
    account_product: str

    @classmethod
    def from_env(cls) -> "KisLiveCredentials":
        return cls(app_key=require_secret("KIS_LIVE_APP_KEY"), app_secret=require_secret("KIS_LIVE_APP_SECRET"),
                   account_no=require_secret("KIS_LIVE_ACCOUNT_NO").reveal(),
                   account_product=os.environ.get("KIS_LIVE_ACCOUNT_PRODUCT")
                   or _file_value("KIS_LIVE_ACCOUNT_PRODUCT") or "01")

    def masked_account(self) -> str:
        return "****" + self.account_no[-4:]


def _file_value(name: str) -> str:
    from ..config import load_secret_file
    return load_secret_file().get(name, "")


class KisLiveReadOnlyClient(KisPaperClient):
    is_paper = False
    _tr_balance = TR_LIVE_BALANCE
    min_interval_sec = 0.5

    def __init__(self, creds: KisLiveCredentials, transport=None, token_cache=None) -> None:
        if account_profile() != "live":
            raise AccountProfileMismatch("실계좌 클라이언트는 STOCKKING_ACCOUNT=live 프로세스에서만 만들 수 있습니다(D-049)")
        self._init_common(creds, transport, KIS_LIVE_BASE_URL, token_cache)
        self._sleep = time.sleep
        self.rate_limit_retries = 0

    def _headers(self, tr_id: str) -> dict:
        # 토큰 발급(실전 도메인 접속)보다 먼저 TR 을 확인 — 허용 밖 TR 이면 아무 요청도 보내지 않음
        if tr_id not in {tr for _, _, tr in READ_ONLY_ALLOWED if tr}:
            raise LiveRequestRefused(f"실계좌 읽기 전용: TR {tr_id} 은 허용 목록 밖이라 보내지 않습니다")
        return super()._headers(tr_id)

    def _call(self, method: str, path: str, headers: dict, body: dict) -> dict:
        tr = (headers or {}).get("tr_id", "")
        if (method, path, tr) not in READ_ONLY_ALLOWED:
            raise LiveRequestRefused(f"실계좌 읽기 전용: {method} {path} {tr or '(TR 없음)'} 은 허용 목록 밖이라 보내지 않습니다")
        for attempt in range(len(READ_RETRY_BACKOFF_SEC) + 1):
            if tr in LEDGER_TRS and self._last_call:
                wait = LEDGER_MIN_INTERVAL_SEC - (time.monotonic() - self._last_call)
                if wait > 0:
                    self._sleep(wait)
            res = super()._call(method, path, headers, body)
            code = str(res.get("msg_cd") or res.get("error_code") or "")
            if code not in RATE_LIMIT_CODES or not tr or attempt == len(READ_RETRY_BACKOFF_SEC):
                return res
            # 조회 TR 의 호출 한도 초과는 처리되지 않은 요청 → 기다렸다가 같은 조회를 다시 보낸다
            self.rate_limit_retries += 1
            self._sleep(READ_RETRY_BACKOFF_SEC[attempt])
        return res

    def place_order(self, *a, **k):
        raise LiveRequestRefused("실계좌 주문은 이 클라이언트에서 항상 거부합니다(읽기 전용, D-057)")

    def cancel_order(self, *a, **k):
        raise LiveRequestRefused("실계좌 정정·취소는 이 클라이언트에서 항상 거부합니다(읽기 전용, D-057)")

    def approval_key(self):
        raise LiveRequestRefused("실계좌 웹소켓은 이 단계 범위 밖입니다")
