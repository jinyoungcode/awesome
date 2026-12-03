"""D-057 2단계 첫 산출물: 실계좌 연결 확인(읽기 전용). 실전 도메인으로는 아무것도 보내지 않는다(가짜 transport)."""
import pytest

from stockking import config
from stockking.broker.kis_live import (KIS_LIVE_BASE_URL, KisLiveCredentials, KisLiveReadOnlyClient,
                                       LiveRequestRefused)
from stockking.config import AccountProfileMismatch, Secret
from stockking.domain import OrderRequest, OrderType, Side
from stockking.ops import connect_check, live_check

CREDS = KisLiveCredentials(Secret("LIVEKEY"), Secret("LIVESECRET"), "12345678", "01")


@pytest.fixture
def live(monkeypatch):
    config._reset_account_profile_for_tests()
    monkeypatch.setenv("STOCKKING_ACCOUNT", "live")


def transport_factory(calls, balance_rt="0"):
    def transport(method, url, headers, body):
        calls.append((method, url, dict(headers), body))
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "T", "expires_in": 86400}
        if "inquire-balance" in url:
            return {"rt_cd": balance_rt, "msg1": "정상" if balance_rt == "0" else "INVALID ACCOUNT",
                    "output1": [{"pdno": "005930", "hldg_qty": "3", "pchs_avg_pric": "70000", "prdt_name": "삼성전자",
                                 "prpr": "71000", "evlu_amt": "213000"}],
                    "output2": [{"dnca_tot_amt": "1234567", "tot_evlu_amt": "1447567", "prvs_rcdl_excc_amt": "1234000"}]}
        if "inquire-price" in url:
            return {"rt_cd": "0", "output": {"stck_prpr": "71000", "stck_sdpr": "70500"}}
        return {"rt_cd": "0"}
    return transport


def client(calls, **kw):
    c = KisLiveReadOnlyClient(CREDS, transport=transport_factory(calls, **kw), token_cache=False)
    c.min_interval_sec = 0
    c._sleep = lambda s: None
    return c


def test_refused_outside_live_profile(monkeypatch):
    config._reset_account_profile_for_tests()
    monkeypatch.delenv("STOCKKING_ACCOUNT", raising=False)
    with pytest.raises(AccountProfileMismatch):
        KisLiveReadOnlyClient(CREDS, transport=lambda *a: {})
    cl = live_check.run(creds_factory=lambda: CREDS)
    assert not cl.passed and "live" in cl.results[0][2]


def test_readonly_check_passes_with_masked_account(live, capsys):
    calls = []
    cl = live_check.run(client_factory=lambda c: client(calls), creds_factory=lambda: CREDS)
    assert cl.passed and cl.finish() == 0
    out = capsys.readouterr().out
    assert "****5678" in out and "12345678" not in out and "삼성전자" not in out and "213,000" not in out
    assert "예수금 1,234,567원" in out and "보유 1종목" in out
    assert all(u.startswith(KIS_LIVE_BASE_URL) for _, u, _, _ in calls)
    trs = [h.get("tr_id") for _, u, h, _ in calls if "tokenP" not in u]
    assert trs == ["TTTC8434R", "FHKST01010100"]                       # 조회 TR 2건만


def test_wrong_key_or_account_fails(live):
    cl = live_check.run(client_factory=lambda c: client([], balance_rt="1"), creds_factory=lambda: CREDS)
    assert not cl.passed and "앱키" in cl.results[-1][2]


def test_orders_and_unlisted_trs_refused_before_sending(live):
    calls = []
    c = client(calls)
    with pytest.raises(LiveRequestRefused):
        c.place_order(OrderRequest("005930", Side.BUY, 1, OrderType.LIMIT, 70_000))
    with pytest.raises(LiveRequestRefused):
        c.cancel_order("1", "005930", 1)
    with pytest.raises(LiveRequestRefused):                            # 허용 목록 밖 조회(일별 체결)도 거부
        c.inquire_daily_orders("20261203")
    with pytest.raises(LiveRequestRefused):                            # 주문 TR 을 _call 로 직접 보내도 거부
        c._call("POST", "/uapi/domestic-stock/v1/trading/order-cash", {"tr_id": "TTTC0012U"}, {})
    assert calls == []                                                  # 증권사로 한 건도 안 나감
    assert c.is_paper is False


def test_connect_check_live_requires_readonly(live):
    with pytest.raises(ValueError, match="--live --readonly"):
        connect_check.main(["--live"])
    with pytest.raises(ValueError):
        connect_check.main(["--live", "--readonly", "--order"])


def test_ledger_rate_limit_backoff_and_interval(live):
    """12/3 실측: EGW00215(원장 초당 거래건수 초과) 2회 → 백오프 재시도 후 통과. 원장 TR 은 토큰 직후 1초 간격."""
    calls, sleeps, n = [], [], {"bal": 0}

    def transport(method, url, headers, body):
        calls.append(headers.get("tr_id", "token"))
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "T", "expires_in": 86400}
        if "inquire-balance" in url:
            n["bal"] += 1
            if n["bal"] <= 2:
                return {"_http_status": 500, "rt_cd": "1", "msg_cd": "EGW00215", "msg1": "원장 초당 거래건수를 초과하였습니다."}
            return {"rt_cd": "0", "output1": [], "output2": [{"dnca_tot_amt": "150000", "tot_evlu_amt": "150000",
                                                               "prvs_rcdl_excc_amt": "150000"}]}
        return {"rt_cd": "0"}
    c = KisLiveReadOnlyClient(CREDS, transport=transport, token_cache=False)
    c.min_interval_sec = 0
    c._sleep = sleeps.append
    bal = c.inquire_balance()
    assert bal["cash"] == 150_000 and c.rate_limit_retries == 2
    assert calls == ["token", "TTTC8434R", "TTTC8434R", "TTTC8434R"]
    assert 1.0 in sleeps and 2.0 in sleeps                                # 백오프 1초, 2초
    assert any(0 < x <= 1.0 for x in sleeps[:1])                         # 토큰 직후 원장 TR 간격


def test_ledger_rate_limit_gives_up_after_backoff(live):
    def transport(method, url, headers, body):
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "T", "expires_in": 86400}
        return {"rt_cd": "1", "msg_cd": "EGW00215", "msg1": "원장 초당 거래건수를 초과하였습니다."}
    c = KisLiveReadOnlyClient(CREDS, transport=transport, token_cache=False)
    c.min_interval_sec = 0
    c._sleep = lambda s: None
    with pytest.raises(RuntimeError, match="EGW00215"):
        c.inquire_balance()
    assert c.rate_limit_retries == 4


def test_order_rate_limit_is_never_resent_and_needs_inquiry(tmp_path):
    """③ 주문 경로에서 EGW00215 → 같은 주문을 다시 보내지 않음. 거부 응답이면 미접수로 기록, 통신 예외면 '미확인'으로
    남겨 체결조회(resolve) 전까지 신규 주문을 막는다(재시도 전 주문 조회 원칙). 실계좌 주문 경로도 같은 라우터를 쓴다."""
    from stockking.audit import Journal
    from stockking.broker.kis import KisPaperClient, KisPaperCredentials
    from stockking.config import TradingMode
    from stockking.domain import AccountSnapshot
    from stockking.execution import OrderRouter
    from stockking.ops.recovery import scan_journal
    from stockking.risk import RiskGate
    sent = []

    def transport(method, url, headers, body):
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "T", "expires_in": 86400}
        sent.append(headers.get("tr_id"))
        return {"_http_status": 500, "rt_cd": "1", "msg_cd": "EGW00215", "msg1": "초당 거래건수 초과"}
    k = KisPaperClient(KisPaperCredentials(Secret("k"), Secret("s"), "12345678", "01"), transport=transport,
                       token_cache=False)
    k.min_interval_sec = 0
    j = Journal(tmp_path / "j.jsonl")
    r = OrderRouter(k, RiskGate(), j, TradingMode.PAPER)
    acct = AccountSnapshot(1_000_000, {}, {"005930": 70_000}, 1_000_000)
    res = r.submit(OrderRequest("005930", Side.BUY, 1, OrderType.LIMIT, 70_000), acct)
    assert len(sent) == 1 and res.status.value == "rejected_by_broker"     # 한 번만 전송, 자동 재전송 없음

    def boom(method, url, headers, body):
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "T", "expires_in": 86400}
        sent.append("x")
        raise TimeoutError("응답 없음")
    k._transport = boom
    o2 = OrderRequest("000660", Side.BUY, 1, OrderType.LIMIT, 70_000)
    r.submit(o2, AccountSnapshot(1_000_000, {}, {"000660": 70_000}, 1_000_000))
    assert sent.count("x") == 1
    rep = scan_journal(tmp_path / "j.jsonl")
    assert o2.client_order_id in rep.unresolved                         # 체결조회로 확인 전까지 신규 주문 차단
