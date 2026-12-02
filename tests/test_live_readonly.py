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
