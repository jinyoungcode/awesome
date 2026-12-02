"""실계좌 연결 확인(읽기 전용) — D-057·D-059. 주문·정정·취소 TR 은 전송 전에 거부한다.

    $env:STOCKKING_ACCOUNT = "live"       # 이 창에서만
    .\\.venv\\Scripts\\python.exe -m stockking.ops.connect_check --live --readonly

조회: 토큰 발급 → 잔고·예수금 조회(TTTC8434R) 1회 → 현재가(FHKST01010100) 1회.
출력: 앱키·계좌 일치 여부(정상 응답), 예수금·D+2 예수금, 보유 종목 수, 계좌번호 끝 4자리. 종목명·수량·평가액은 출력하지 않는다.
"""

from __future__ import annotations

from ..broker.kis_live import KisLiveCredentials, KisLiveReadOnlyClient
from ..config import account_profile
from .common import Checklist


def run(client_factory=None, creds_factory=KisLiveCredentials.from_env, symbol: str = "005930") -> Checklist:
    cl = Checklist("실계좌 연결 확인(읽기 전용)")
    if account_profile() != "live":
        cl.check("0. live 프로필", False, '이 창에서 $env:STOCKKING_ACCOUNT = "live" 를 먼저 입력하세요(D-049)')
        return cl
    try:
        creds = creds_factory()
    except Exception as e:  # noqa: BLE001
        cl.check("1. live 키 파일 읽기", False, str(e))
        return cl
    cl.check("1. live 키 파일 읽기", True, f"계좌 {creds.masked_account()}-{creds.account_product}")
    kis = (client_factory or KisLiveReadOnlyClient)(creds)
    try:
        bal = kis.inquire_balance()
    except Exception as e:  # noqa: BLE001
        cl.check("2. 잔고·예수금 조회(앱키·계좌 일치)", False, f"{e} — 앱키가 이 계좌에서 발급됐는지, 계좌번호·상품코드 확인")
        return cl
    cl.check("2. 잔고·예수금 조회(앱키·계좌 일치)", True,
             f"예수금 {bal['cash']:,}원 · D+2 {bal.get('cash_d2', 0):,}원 · 보유 {len(bal.get('positions') or {})}종목")
    try:
        q = kis.inquire_price(symbol)
        cl.check("3. 시세 1회", q["price"] > 0, f"{symbol} 현재가 {q['price']:,}원")
    except Exception as e:  # noqa: BLE001
        cl.check("3. 시세 1회", False, str(e))
    return cl


def main(argv: list[str] | None = None) -> int:
    return run().finish()
