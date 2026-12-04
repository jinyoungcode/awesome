"""대표 PC 매일 작업 실행기 — Windows 작업 스케줄러가 부르는 단일 진입점 (대표 결정 12/4).

    .\\.venv\\Scripts\\python.exe -m stockking.ops.scheduler run morning            # 실제 실행
    .\\.venv\\Scripts\\python.exe -m stockking.ops.scheduler run evening --what-if  # 실행할 명령만 출력
    .\\.venv\\Scripts\\python.exe -m stockking.ops.scheduler trading-day [YYYY-MM-DD]

작업(평일, scripts\\scheduler\\register_tasks.ps1 이 등록):
    morning 08:05  pull --ff-only → pytest → ledger_close --open → startup_check → connect_check → S02 submit(계획 있을 때)
    ws      08:50  ws_record --until 1540 (모의 키 시세 수신만)
    cancel  15:15  S02 지정가 잔량 취소(모의) + live sweep(LIVE_TRADING_APPROVED 이고 run_approval --check 통과일 때만 — D-062 자동 시작)
    close   15:45  sync → ledger_close --close → daily_reconcile → verify(계획 있을 때) → paper_report
    evening 18:35  자료 워크트리 갱신 → minute → minute-reconcile → s02-inputs → bars-audit → plan(실행일 = 다음 거래일)

공통: 휴장일이면 건너뜀(종료코드 0), 작업별 잠금으로 중복 실행 방지, 늦게 깨어나 마감 시각을 넘겼으면 건너뛰고 경보,
로그 <data>\\ops_log\\<날짜>_<작업>.log, 실패 시 <data>\\ops_log\\ALERT_<날짜>_<작업>.txt (+ 텔레그램: 알림 모듈 구현 후).
종료코드: 0 정상·건너뜀, 1 단계 실패, 3 이미 실행 중.
실계좌 주문은 이 실행기가 직접 하지 않는다. live 단계는 LIVE_TRADING_APPROVED 와 run_approval --check 를 그대로 따른다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

# KRX 휴장일(주말 제외). 2026 은 공휴일·대체공휴일·선거일·연말 휴장 기준 — 자료팀 캘린더 파일이 있으면 그것을 더한다.
KRX_HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02", "2026-05-01", "2026-05-05",
    "2026-05-25", "2026-06-03", "2026-08-17", "2026-09-24", "2026-09-25", "2026-10-05", "2026-10-09",
    "2026-12-25", "2026-12-31", "2027-01-01",
)}
HOLIDAYS_KNOWN_UNTIL = date(2027, 1, 31)       # 이후 날짜는 휴장일 파일 갱신 필요 경보(평일은 거래일로 본다)

# 늦게 깨어났을 때 그 작업을 하지 않는 시각(절전 해제 뒤 StartWhenAvailable 로 뒤늦게 뜬 경우)
DEADLINES = {"morning": time(8, 45), "ws": time(15, 30), "intraday_paper": time(15, 0), "cancel": time(15, 25), "close": time(23, 0),
             "evening": time(23, 30)}
LOCK_STALE_HOURS = 10


def data_dir() -> Path:
    return Path(os.environ.get("STOCKKING_DATA_DIR") or os.environ.get("STOCKKING_DATA_ROOT")
                or Path.home() / "stockking-data")


def holidays() -> set[date]:
    out = set(KRX_HOLIDAYS)
    f = data_dir() / "calendar" / "kr_holidays.txt"          # 한 줄에 YYYY-MM-DD (자료팀 제공 시)
    if f.exists():
        for line in f.read_text(encoding="utf-8-sig").split():
            try:
                out.add(date.fromisoformat(line.strip()[:10]))
            except ValueError:
                continue
    return out


def is_trading_day(d: date, hol: set[date] | None = None) -> bool:
    return d.weekday() < 5 and d not in (holidays() if hol is None else hol)


def next_trading_day(d: date, hol: set[date] | None = None) -> date:
    hol = holidays() if hol is None else hol
    n = d + timedelta(days=1)
    while not is_trading_day(n, hol):
        n += timedelta(days=1)
    return n


@dataclass
class Step:
    title: str
    argv: list[str]
    cwd: Path = REPO
    stop_on_fail: bool = False
    after: object = None          # 성공 시 호출(예: last_plan.json 저장)


@dataclass
class Plan:
    job: str
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _py() -> str:
    return sys.executable


def _git() -> str:
    g = os.environ.get("STOCKKING_GIT")
    if g:
        return g
    win = Path(r"C:\Program Files\Git\cmd\git.exe")
    return str(win) if win.exists() else "git"


def _mod(m: str, *args: str) -> list[str]:
    return [_py(), "-m", m, *args]


def last_plan_path() -> Path:
    from ..paths import var_root
    return var_root() / "s02" / "last_plan.json"


def _read_last_plan() -> dict | None:
    p = last_plan_path()
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8-sig"))
    return None


def _input_args(plan: dict) -> list[str]:
    d = Path(plan["data_dir"])
    return ["--bars", str(d / "bars.csv"), "--universe", str(d / "universe.txt"), "--markets", str(d / "markets.csv"),
            "--index", str(d / "index.csv"), "--signal-date", plan["signal_date"], "--exec-date", plan["exec_date"]]


def build_plan(job: str, today: date, operator: str = "대표") -> Plan:
    from .. import config
    p = Plan(job)
    dd = data_dir()
    if job == "morning":
        p.steps += [
            Step("코드 갱신 (git pull --ff-only)", [_git(), "pull", "--ff-only"], stop_on_fail=True),
            Step("테스트 (빠른 세트)", _mod("pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"), stop_on_fail=True),
            Step("장부 시작점 저장", _mod("stockking.ops.ledger_close", "--open"), stop_on_fail=True),
            Step("시작 전 점검", _mod("stockking.ops.startup_check"), stop_on_fail=True),
            Step("연결 점검(주문 없음)", _mod("stockking.ops.connect_check"), stop_on_fail=True),
        ]
        plan = _read_last_plan()
        if plan and plan.get("exec_date") == today.isoformat():
            p.steps.append(Step(f"S02 주문계획 제출 (신호일 {plan['signal_date']})",
                                _mod("stockking.ops.s02_runner", "submit", "--operator", operator,
                                     "--signal-date", plan["signal_date"])))
        else:
            p.notes.append(f"오늘 실행할 S02 계획 없음(last_plan exec_date={plan and plan.get('exec_date')}) — 제출 건너뜀")
    elif job == "ws":
        syms = dd / "watch_p0.txt"
        p.steps.append(Step("실시간 시세 기록(주문 없음)",
                            _mod("stockking.ops.ws_record", "--symbols-file", str(syms), "--until", "1540",
                                 "--data-root", str(dd))))
    elif job == "intraday_paper":
        # D-064: 모의 단타 러너 — 시세 기록(ws_record 와 같은 원문·분봉)을 겸한다. ws 작업과 동시에 돌리지 않음
        p.steps.append(Step("장중 러너(모의 단타, 시세 기록 겸함)",
                            _mod("stockking.ops.intraday_paper", "run", "--until", "1540", "--data-root", str(dd))))
    elif job == "cancel":
        p.steps.append(Step("S02 지정가 잔량 취소(모의)", _mod("stockking.ops.s02_runner", "cancel", "--operator", operator)))
        if not config.LIVE_TRADING_APPROVED:
            p.notes.append("live sweep 비활성 — LIVE_TRADING_APPROVED=False")
        else:
            p.notes.append("live sweep: 실전 L_TECH 명령 구현 후 연결(run_approval --check 통과 시에만)")
    elif job == "close":
        p.steps += [
            Step("체결 → 가상 장부 반영", _mod("stockking.ops.s02_runner", "sync")),
            Step("회계 장부·잔고 대사 (C1)", _mod("stockking.ops.ledger_close", "--close")),
            Step("주문 내역 대사·중복 (C3)", _mod("stockking.ops.daily_reconcile")),
        ]
        plan = _read_last_plan()
        if plan and plan.get("exec_date") == today.isoformat():
            p.steps.append(Step("신호 일치 (C2)", _mod("stockking.ops.s02_runner", "verify", *_input_args(plan))))
        p.steps.append(Step("점검표 C1~C6", _mod("stockking.ops.paper_report")))
    elif job == "evening":
        dw = Path(os.environ.get("STOCKKING_DATA_WORKTREE") or REPO.parent / "awesome-data")
        collect = [_py(), str(dw / "teams" / "02-data" / "collectors" / "collect.py")]
        cons = dd / "constituents"
        k = ["--kospi200", str(cons / "kospi200.csv"), "--kosdaq150", str(cons / "kosdaq150.csv")]
        out = dd / "s02_inputs" / today.isoformat()
        # 대표PC 실측: 늘 0.5초로 돌림(그래도 EGW00201 재시도 수백 건). 날짜는 기본값(오늘)에 기대지 않고 명시.
        pace = ["--date", today.isoformat(), "--interval", os.environ.get("STOCKKING_COLLECT_INTERVAL", "0.5")]
        exec_d = next_trading_day(today)
        prev = sorted(x for x in (dd / "s02_inputs").glob("20*") if x.name < today.isoformat()) \
            if (dd / "s02_inputs").exists() else []
        audit = ["bars-audit", "--bars", str(out / "bars.csv"), "--minute-date", today.isoformat()]
        if prev:
            audit += ["--other-bars", str(prev[-1] / "bars.csv")]
        new_plan = {"signal_date": today.isoformat(), "exec_date": exec_d.isoformat(), "data_dir": str(out)}
        p.steps += [
            Step("자료 워크트리 갱신 (fetch)", [_git(), "fetch", "origin", "claude/stock-king-02-data"], cwd=dw,
                 stop_on_fail=True),
            Step("자료 워크트리 갱신 (checkout)", [_git(), "checkout", "--detach", "FETCH_HEAD"], cwd=dw,
                 stop_on_fail=True),
            Step("당일 분봉 적재", collect + ["minute", *k, *pace], cwd=dw),
            Step("실시간 분봉 대조", collect + ["minute-reconcile", "--date", today.isoformat()], cwd=dw),
            Step(f"단타 후보 ({exec_d})", _mod("stockking.ops.intraday_paper", "prep", "--date", exec_d.isoformat(),
                                               "--data-root", str(dd))),
            Step("S02 입력 파일", collect + ["s02-inputs", *k, "--out", str(out), *pace], cwd=dw, stop_on_fail=True),
            Step("일봉 점검", collect + audit, cwd=dw),
            Step(f"S02 주문계획 (신호일 {today} → 실행일 {exec_d})",
                 _mod("stockking.ops.s02_runner", "plan", *_input_args(new_plan)), stop_on_fail=True,
                 after=lambda: _save_last_plan(new_plan)),
        ]
    else:
        raise ValueError(f"알 수 없는 작업: {job}")
    return p


def _save_last_plan(plan: dict) -> None:
    f = last_plan_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 잠금·로그·경보
def ops_log_dir() -> Path:
    d = data_dir() / "ops_log"
    d.mkdir(parents=True, exist_ok=True)
    return d


def acquire_job_lock(job: str, now: datetime | None = None) -> Path | None:
    """작업별 잠금. 살아 있는 PID 가 잡고 있으면 None. 죽은 PID·오래된 잠금은 넘겨받는다."""
    from .common import _pid_alive
    lock = ops_log_dir() / "locks" / f"{job}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now()
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                held = json.loads(lock.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                held = {}
            started = datetime.fromisoformat(held.get("ts", "2000-01-01T00:00:00"))
            if _pid_alive(int(held.get("pid", 0))) and now - started < timedelta(hours=LOCK_STALE_HOURS):
                return None
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "job": job, "ts": now.isoformat(timespec="seconds")}, fh)
        return lock
    return None


def done_marker(job: str, day: date) -> Path:
    """정상 완료 표시 — 스케줄러와 세션의 대신 실행(scheduler run)이 같은 날 같은 작업을 두 번 하지 않게."""
    return ops_log_dir() / f"DONE_{day:%Y%m%d}_{job}"


def write_alert(job: str, day: date, lines: list[str]) -> Path:
    f = ops_log_dir() / f"ALERT_{day:%Y%m%d}_{job}.txt"
    f.write_text("\n".join([f"{datetime.now():%Y-%m-%d %H:%M:%S} 작업 {job} 확인 필요"] + lines) + "\n", encoding="utf-8")
    _notify(f"[주식왕] {job} 확인 필요: " + "; ".join(lines)[:300])
    return f


def _notify(text: str) -> None:
    """텔레그램 알림 — 알림 모듈(ops.notify) 구현 뒤 연결. 없으면 조용히 넘어간다(ALERT 파일이 기준)."""
    try:
        from . import notify          # type: ignore[attr-defined]
    except ImportError:
        return
    try:
        notify.send(text)
    except Exception:                 # 알림 실패가 작업 결과를 바꾸지 않게
        pass


class _Tee:
    def __init__(self, path: Path) -> None:
        self.fh = path.open("a", encoding="utf-8")

    def __call__(self, msg: str = "") -> None:
        print(msg, flush=True)
        self.fh.write(msg + "\n")
        self.fh.flush()


def run_job(job: str, today: date | None = None, now: datetime | None = None, what_if: bool = False,
            runner=None, operator: str = "대표", force: bool = False) -> int:
    now = now or datetime.now()
    today = today or now.date()
    hol = holidays()
    log = (lambda m="": print(m, flush=True)) if what_if else _Tee(ops_log_dir() / f"{today:%Y%m%d}_{job}.log")
    log(f"=== {now:%Y-%m-%d %H:%M:%S} 작업 {job}{' (미리보기)' if what_if else ''} ===")
    if today > HOLIDAYS_KNOWN_UNTIL:
        log(f"  경고: 휴장일 목록이 {HOLIDAYS_KNOWN_UNTIL} 까지만 있습니다 — {data_dir() / 'calendar' / 'kr_holidays.txt'} 갱신 필요")
    if not is_trading_day(today, hol):
        log(f"  휴장일({today}) — 건너뜀")
        return 0
    if not what_if and now.time() > DEADLINES[job]:
        msg = f"늦게 시작({now:%H:%M}, 마감 {DEADLINES[job]:%H:%M}) — 실행하지 않음"
        log("  " + msg)
        write_alert(job, today, [msg])
        return 1
    done = done_marker(job, today)
    if done.exists() and not force and not what_if:
        log(f"  오늘 이미 정상 완료({done.read_text(encoding='utf-8').strip()}) — 다시 실행하지 않음(--force 로만)")
        return 0
    plan = build_plan(job, today, operator)
    for n in plan.notes:
        log(f"  참고: {n}")
    if what_if:
        for i, s in enumerate(plan.steps, 1):
            log(f"  {i}. {s.title}{' [실패 시 중단]' if s.stop_on_fail else ''}\n     cwd={s.cwd}\n     {' '.join(s.argv)}")
        return 0
    lock = acquire_job_lock(job, now)
    if lock is None:
        log("  같은 작업이 이미 실행 중 — 건너뜀")
        return 3
    env = dict(os.environ, PYTHONUTF8="1")
    env.setdefault("STOCKKING_OPERATING_CAPITAL", "auto")
    env.setdefault("STOCKKING_DATA_DIR", str(data_dir()))
    # 12/4 실측: 자료팀 s02-inputs 는 cwd=awesome-data 라 운용 금액 auto 파일(메인 저장소 var\operating_capital.json)을
    # 못 찾고 기본 150,000원으로 계산했다 → 메인 저장소 기준 절대 경로를 넘긴다.
    if "STOCKKING_AUTO_CAPITAL_FILE" not in env:
        from ..risk.stages import _auto_capital_file
        cap = Path(_auto_capital_file())
        env["STOCKKING_AUTO_CAPITAL_FILE"] = str(cap if cap.is_absolute() else (REPO / cap).resolve())
    env.pop("STOCKKING_ACCOUNT", None)           # 모의 일정 — live 프로필이 섞이지 않게(live 단계는 따로 연결)
    run = runner or (lambda s: _subprocess(s, env, log))
    failures: list[str] = []
    try:
        for s in plan.steps:
            log(f"\n--- {s.title} ---")
            code = run(s)
            if code != 0:
                failures.append(f"{s.title} (종료코드 {code})")
                if s.stop_on_fail:
                    log("  중단: 이후 단계를 실행하지 않습니다")
                    break
            elif s.after:
                s.after()
    finally:
        lock.unlink(missing_ok=True)
    if failures:
        write_alert(job, today, failures)
        log(f"\n== {job}: 확인 필요 {len(failures)}건 ==")
        for f in failures:
            log(f"  - {f}")
        return 1
    done.write_text(f"{datetime.now():%H:%M:%S} pid {os.getpid()}", encoding="utf-8")
    log(f"\n== {job}: 모두 정상 ==")
    return 0


def _subprocess(s: Step, env: dict, log) -> int:
    try:
        pr = subprocess.run(s.argv, cwd=s.cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        log(f"  실행 실패: {e}")
        return 127
    for line in (pr.stdout or "").splitlines():
        log("  " + line)
    return pr.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("job", choices=sorted(DEADLINES))
    r.add_argument("--what-if", action="store_true", help="실행할 명령만 출력(아무것도 실행하지 않음)")
    r.add_argument("--date", type=date.fromisoformat, help="미리보기용 날짜")
    r.add_argument("--force", action="store_true", help="오늘 이미 정상 완료된 작업도 다시 실행(확인 뒤에만)")
    t = sub.add_parser("trading-day")
    t.add_argument("day", nargs="?", type=date.fromisoformat, default=date.today())
    a = ap.parse_args(argv)
    if a.cmd == "trading-day":
        ok = is_trading_day(a.day)
        print(f"{a.day}: {'거래일' if ok else '휴장일'} · 다음 거래일 {next_trading_day(a.day)}")
        return 0 if ok else 1
    return run_job(a.job, today=a.date, what_if=a.what_if, force=a.force)


if __name__ == "__main__":
    raise SystemExit(main())
