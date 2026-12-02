"""D-060: 첫 1주(5거래일)만 매일 ON 승인, 6거래일째부터 자동 시작. 조건 위반·첫 주 장애 처리."""
from datetime import date, timedelta

import pytest

from stockking import config
from stockking.ops import run_approval as ra

OK = [("startup_check", True, "통과"), ("킬스위치·KILL_ALL", True, "꺼짐")]
D0 = date(2026, 12, 7)


@pytest.fixture
def live(monkeypatch):
    config._reset_account_profile_for_tests()
    monkeypatch.setenv("STOCKKING_ACCOUNT", "live")


def day(i):
    return D0 + timedelta(days=i)


def test_first_five_days_need_approval_then_auto_start(live):
    for i in range(5):
        dec = ra.decide(OK, today=day(i))
        assert not dec.start and dec.notify and "대표의 오늘 운용 ON 승인" in dec.reasons[0]
        ra.approve("대표", day(i))
        assert ra.decide(OK, today=day(i)).mode == "approved"
    dec = ra.decide(OK, today=day(5))                        # 6거래일째: 승인 없이 자동 시작
    assert dec.start and dec.mode == "auto" and "6거래일째" in dec.reasons[0]


def test_precondition_failure_blocks_and_requests_approval(live):
    for i in range(5):
        ra.approve("대표", day(i))
    bad = OK + [("미해결 경보(15:20 잔량·ALERT·DAY_HALT 다음 날 차단)", False, "ALERT_LTECH")]
    dec = ra.decide(bad, today=day(5))
    assert not dec.start and dec.notify and any("ALERT_LTECH" in r for r in dec.reasons)
    ra.approve("대표", day(5))                                # 승인해도 안전 조건은 대신하지 않음
    assert not ra.decide(bad, today=day(5)).start


def test_first_week_incident_holds_transition_until_confirmed(live):
    for i in range(5):
        ra.approve("대표", day(i))
    ra.record_incident("limit_hit", "일중 -5%", day=day(2))
    dec = ra.decide(OK, today=day(5))
    assert not dec.start and "첫 1주 장애" in dec.reasons[0]
    ra.approve("대표", day(5))
    assert ra.decide(OK, today=day(5)).mode == "approved"      # 보류 중에는 매일 승인으로 운용
    ra.confirm_transition("총괄")
    assert ra.decide(OK, today=day(6)).mode == "auto"


def test_incident_after_first_week_does_not_hold(live):
    for i in range(5):
        ra.approve("대표", day(i))
    ra.record_incident("order_errors", day=day(6))
    assert ra.decide(OK, today=day(7)).mode == "auto"


def test_only_ceo_approves_and_live_only(live, monkeypatch):
    with pytest.raises(ValueError):
        ra.approve("총괄", day(0))
    config._reset_account_profile_for_tests()
    monkeypatch.setenv("STOCKKING_ACCOUNT", "paper")
    with pytest.raises(PermissionError):
        ra.approve("대표", day(0))


def test_gather_preconditions_reads_kill_switch_alerts_and_last_recon(live, monkeypatch):
    import json
    from stockking.paths import var_root
    monkeypatch.delenv("STOCKKING_KILL_SWITCH_FILE", raising=False)
    names = lambda: {n: ok for n, ok, _ in ra.gather_preconditions(day(5))}   # noqa: E731
    assert all(names().values())
    (var_root() / "reconcile").mkdir(parents=True)
    (var_root() / "reconcile" / "ledger_20261211.json").write_text(json.dumps({"date": "20261211", "recon_status": "DIFF"}),
                                                                 encoding="utf-8")
    (var_root() / "ALERT_LTECH").write_text("x", encoding="utf-8")
    (var_root() / "KILL_SWITCH").write_text("off by 대표", encoding="utf-8")
    n = names()
    assert not n["전일 대사·마감"] and not n["미해결 경보(15:20 잔량·ALERT·DAY_HALT 다음 날 차단)"] and not n["킬스위치·KILL_ALL"]
