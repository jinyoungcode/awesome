"""D-062: 첫날부터 자동 시작. 시작 전 조건 위반·미확인 실계좌 사건이면 시작 안 함 + 대표 알림. L_TECH 1회차 알림."""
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


def test_auto_start_from_first_day(live):
    dec = ra.decide(OK, today=day(0))
    assert dec.start and dec.mode == "auto" and not dec.notify


def test_precondition_failure_blocks_and_notifies(live):
    bad = OK + [("미해결 경보(15:20 잔량·ALERT·DAY_HALT 다음 날 차단)", False, "ALERT_LTECH")]
    dec = ra.decide(bad, today=day(0))
    assert not dec.start and dec.notify and any("ALERT_LTECH" in r for r in dec.reasons)


def test_incident_stops_next_auto_start_until_ceo_confirms(live):
    ra.record_incident("limit_hit", "일중 -5%", day=day(0))
    dec = ra.decide(OK, today=day(1))
    assert not dec.start and dec.notify and "대표 확인 전" in dec.reasons[0]
    assert not ra.decide(OK, today=day(30)).start                  # 기간과 무관(첫 주 한정 아님)
    with pytest.raises(ValueError):
        ra.confirm("총괄")
    ra.confirm("대표", "원인 확인")
    assert ra.decide(OK, today=day(1)).start
    ra.record_incident("order_errors", day=day(1))                  # 확인 뒤 새 사건은 다시 멈춤
    assert not ra.decide(OK, today=day(2)).start


def test_confirm_does_not_override_preconditions(live):
    ra.record_incident("recon_diff", day=day(0))
    ra.confirm("대표")
    bad = OK + [("킬스위치·KILL_ALL", False, "켜짐")]
    assert not ra.decide(bad, today=day(1)).start


def test_old_d060_state_file_is_read(live):
    import json
    p = ra.state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"approvals": [{"date": "2026-12-07", "operator": "대표"}],
                             "incidents": [{"date": "2026-12-07", "kind": "limit_hit", "note": ""}],
                             "transition_confirmed": None, "decision": "D-060"}), encoding="utf-8")
    assert not ra.decide(OK, today=day(1)).start
    ra.confirm("대표")
    assert ra.decide(OK, today=day(1)).start


def test_first_run_notice_for_ltech(live):
    assert ra.first_run_notice("L_TECH")
    ra.record_run("L_TECH", day(0))
    assert not ra.first_run_notice("L_TECH") and ra.first_run_notice("L_SWING")


def test_live_only_and_approve_retired(live, monkeypatch, capsys):
    monkeypatch.setattr(ra, "gather_preconditions", lambda: OK)
    assert ra.main(["--approve", "--operator", "대표"]) == 2
    assert "D-062" in capsys.readouterr().out
    config._reset_account_profile_for_tests()
    monkeypatch.setenv("STOCKKING_ACCOUNT", "paper")
    with pytest.raises(PermissionError):
        ra.record_incident("x")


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


def test_derisk_notice_once_per_episode(live):
    """리스크실 12/4: −15% 는 시작을 막지 않고, 처음 도달한 날 정보 알림 1회."""
    assert ra.derisk_notice(140_000, 150_000, day(0)) is None            # −6.7%
    msg = ra.derisk_notice(127_000, 150_000, day(1))                      # −15.3%
    assert msg and "50% 축소" in msg and "−15.3%" in msg
    assert ra.derisk_notice(120_000, 150_000, day(2)) is None             # 같은 구간 — 다시 안 알림
    assert ra.decide(OK, today=day(2)).start                              # 시작은 막지 않음
    assert ra.derisk_notice(140_000, 150_000, day(3)) is None             # 회복 → 표시 해제
    assert ra.derisk_notice(127_000, 150_000, day(4))                     # 다시 도달하면 그날 1회
