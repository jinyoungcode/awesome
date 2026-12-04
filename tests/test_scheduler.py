"""대표 PC 매일 작업 실행기(12/4 대표 결정) — 실제 명령은 돌리지 않고 가짜 runner 로 순서·중단·잠금·경보만 확인."""
import json
import os
from datetime import date, datetime

import pytest

from stockking.ops import scheduler as sch


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKKING_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("STOCKKING_ACCOUNT", raising=False)
    monkeypatch.setattr(sch, "last_plan_path", lambda: tmp_path / "var" / "s02" / "last_plan.json")
    return tmp_path


FRI = date(2026, 12, 4)


def test_trading_calendar():
    assert sch.is_trading_day(FRI) and not sch.is_trading_day(date(2026, 12, 5))
    assert not sch.is_trading_day(date(2026, 12, 25)) and not sch.is_trading_day(date(2026, 12, 31))
    assert sch.next_trading_day(FRI) == date(2026, 12, 7)
    assert sch.next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert sch.next_trading_day(date(2026, 12, 30)) == date(2027, 1, 4)


def test_holiday_file_extends_calendar(_dirs):
    f = _dirs / "data" / "calendar" / "kr_holidays.txt"
    f.parent.mkdir(parents=True)
    f.write_text("2026-12-07\n", encoding="utf-8")
    assert not sch.is_trading_day(date(2026, 12, 7))


def test_holiday_skips_without_running():
    calls = []
    assert sch.run_job("morning", today=date(2026, 12, 25), now=datetime(2026, 12, 25, 8, 5),
                       runner=lambda s: calls.append(s) or 0) == 0
    assert calls == []


def test_morning_order_and_submit_only_when_plan_is_for_today(_dirs):
    titles = [s.title for s in sch.build_plan("morning", FRI).steps]
    assert titles[0].startswith("코드 갱신") and "테스트" in titles[1] and not any("제출" in t for t in titles)
    sch._save_last_plan({"signal_date": "2026-12-03", "exec_date": "2026-12-04", "data_dir": "x"})
    steps = sch.build_plan("morning", FRI).steps
    assert steps[-1].title.startswith("S02 주문계획 제출") and "--signal-date" in steps[-1].argv
    assert sch.build_plan("morning", date(2026, 12, 7)).steps[-1].title.startswith("연결 점검")


def test_stop_on_fail_and_alert(_dirs):
    ran = []

    def runner(s):
        ran.append(s.title)
        return 1 if "테스트" in s.title else 0
    code = sch.run_job("morning", today=FRI, now=datetime(2026, 12, 4, 8, 5), runner=runner)
    assert code == 1 and len(ran) == 2                                   # pull, pytest 뒤 중단 — 주문 단계까지 가지 않음
    alert = _dirs / "data" / "ops_log" / "ALERT_20261204_morning.txt"
    assert alert.exists() and "테스트" in alert.read_text(encoding="utf-8")
    assert (_dirs / "data" / "ops_log" / "20261204_morning.log").exists()
    assert not (_dirs / "data" / "ops_log" / "locks" / "morning.lock").exists()   # 실패해도 잠금 해제


def test_close_continues_after_failure(_dirs):
    ran = []
    code = sch.run_job("close", today=FRI, now=datetime(2026, 12, 4, 15, 45),
                       runner=lambda s: ran.append(s.title) or (1 if "sync" in " ".join(s.argv) else 0))
    assert code == 1 and len(ran) == 4                                   # sync 실패해도 대사·점검표는 실행


def test_late_wake_skips_with_alert(_dirs):
    calls = []
    code = sch.run_job("morning", today=FRI, now=datetime(2026, 12, 4, 10, 30), runner=lambda s: calls.append(s) or 0)
    assert code == 1 and calls == [] and (_dirs / "data" / "ops_log" / "ALERT_20261204_morning.txt").exists()


def test_lock_prevents_duplicate(_dirs):
    now = datetime(2026, 12, 4, 15, 45)
    lock = sch.acquire_job_lock("close", now)
    assert lock is not None and sch.acquire_job_lock("close", now) is None
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: 0) == 3
    lock.write_text(json.dumps({"pid": 999999, "ts": now.isoformat()}), encoding="utf-8")    # 죽은 PID
    assert sch.acquire_job_lock("close", now) is not None


def test_evening_plan_saves_last_plan_and_uses_next_trading_day(_dirs):
    seen = []
    code = sch.run_job("evening", today=date(2026, 12, 24), now=datetime(2026, 12, 24, 18, 35),
                       runner=lambda s: seen.append(s) or 0)
    assert code == 0
    plan_step = seen[-1]
    assert "--exec-date" in plan_step.argv and plan_step.argv[plan_step.argv.index("--exec-date") + 1] == "2026-12-28"
    saved = json.loads(sch.last_plan_path().read_text(encoding="utf-8"))
    assert saved["exec_date"] == "2026-12-28" and saved["signal_date"] == "2026-12-24"
    coll = [s.argv for s in seen if "collect.py" in " ".join(s.argv)]
    assert [a[2] for a in coll][:3] == ["minute", "minute-reconcile", "s02-inputs"]
    for a in (coll[0], coll[2]):                                         # minute·s02-inputs: 날짜 명시, 0.5초 간격
        assert a[a.index("--date") + 1] == "2026-12-24" and a[a.index("--interval") + 1] == "0.5"


def test_evening_plan_not_saved_when_plan_fails(_dirs):
    sch.run_job("evening", today=FRI, now=datetime(2026, 12, 4, 18, 35),
                runner=lambda s: 1 if "plan" in s.argv else 0)
    assert not sch.last_plan_path().exists()


def test_cancel_job_has_no_live_steps_while_locked():
    plan = sch.build_plan("cancel", FRI)
    assert [s.argv[3] for s in plan.steps] == ["cancel"] and any("LIVE_TRADING_APPROVED=False" in n for n in plan.notes)


def test_what_if_runs_nothing(capsys):
    assert sch.run_job("evening", today=FRI, what_if=True, runner=lambda s: pytest.fail("실행됨")) == 0
    out = capsys.readouterr().out
    assert "s02-inputs" in out and "미리보기" in out


def test_account_env_removed(monkeypatch):
    monkeypatch.setenv("STOCKKING_ACCOUNT", "live")
    seen = {}
    monkeypatch.setattr(sch, "_subprocess", lambda s, env, log: seen.update(env) or 0)
    sch.run_job("cancel", today=FRI, now=datetime(2026, 12, 4, 15, 15))
    assert "STOCKKING_ACCOUNT" not in seen and seen["PYTHONUTF8"] == "1"
    assert os.environ["STOCKKING_ACCOUNT"] == "live"


def test_done_marker_blocks_second_run_same_day(_dirs):
    """스케줄러가 정상 완료한 작업을 PC 세션이 '안 돈 줄 알고' 다시 돌려도 실행되지 않는다(잠금은 실행 중에만 막음)."""
    ran = []
    now = datetime(2026, 12, 4, 15, 45)
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: ran.append(1) or 0) == 0
    n = len(ran)
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: ran.append(1) or 0) == 0 and len(ran) == n
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: ran.append(1) or 0, force=True) == 0
    assert len(ran) == 2 * n


def test_failed_run_can_be_retried(_dirs):
    now = datetime(2026, 12, 4, 15, 45)
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: 1) == 1
    assert not sch.done_marker("close", FRI).exists()
    assert sch.run_job("close", today=FRI, now=now, runner=lambda s: 0) == 0


def test_evening_env_points_auto_capital_to_main_repo(monkeypatch):
    """12/4: 자료팀 s02-inputs(cwd=awesome-data)가 var\\operating_capital.json 을 못 찾아 150,000원으로 계산."""
    monkeypatch.delenv("STOCKKING_AUTO_CAPITAL_FILE", raising=False)
    seen = {}
    monkeypatch.setattr(sch, "_subprocess", lambda s, env, log: seen.update(env) or 0)
    sch.run_job("close", today=FRI, now=datetime(2026, 12, 4, 15, 45))
    cap = seen["STOCKKING_AUTO_CAPITAL_FILE"]
    assert os.path.isabs(cap) and cap.endswith("operating_capital.json") and str(sch.REPO) in cap


def test_intraday_paper_job_and_evening_prep():
    p = sch.build_plan("intraday_paper", FRI)
    assert p.steps[0].argv[2:4] == ["stockking.ops.intraday_paper", "run"]
    assert sch.DEADLINES["intraday_paper"].hour == 15
    ev = sch.build_plan("evening", FRI).steps
    prep = [s for s in ev if s.argv[2:3] == ["stockking.ops.intraday_paper"]][0]
    assert prep.argv[prep.argv.index("--date") + 1] == "2026-12-07" and not prep.stop_on_fail
    titles = [s.title for s in ev]
    assert titles.index(prep.title) < [i for i, t in enumerate(titles) if t.startswith("S02 입력")][0]
