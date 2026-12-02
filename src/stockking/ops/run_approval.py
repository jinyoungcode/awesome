"""실전 운용 ON 승인과 자동 시작 (D-012 → D-060). live 프로필 전용.

    $env:STOCKKING_ACCOUNT = "live"
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --status
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --approve --operator 대표          # 오늘 운용 ON 승인
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --check                           # 시작 가능 여부(종료코드 0/1)
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --record-incident limit_hit --note "일중 -5%"
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --confirm-transition --operator 총괄

규칙(D-060):
- 첫 5거래일(승인받아 운용한 날 5일)은 그날의 대표 승인(--operator 대표, 날짜)이 있어야 시작.
- 6거래일째부터 auto_start: 승인 없이 시작하되, 시작 전 조건이 하나라도 걸리면 시작하지 않고 승인 요청 알림.
- 첫 1주 안에 장애·한도 도달(incident)이 있으면 자동 시작 전환 보류 → 총괄 확인(--confirm-transition) 전까지 매일 승인.
- 승인한 날에도 시작 전 조건은 똑같이 검사(승인이 안전 검사를 대신하지 않음).
- OFF 는 기존 킬스위치 명령(kill_all --trip, 계좌 KILL_SWITCH) 그대로 — 켜져 있으면 시작 전 조건에서 막힌다.
상태 파일: var\\live\\run_approval.json (승인·사건·전환 기록, append 성격으로만 갱신)
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from ..config import account_profile
from ..paths import var_root

FIRST_WEEK_DAYS = 5
APPROVER = "대표"


def state_path() -> Path:
    return var_root() / "run_approval.json"


def _load(path: Path | None = None) -> dict:
    p = path or state_path()
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"approvals": [], "incidents": [], "transition_confirmed": None, "decision": "D-060"}


def _save(st: dict, path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _require_live() -> None:
    if account_profile() != "live":
        raise PermissionError('운용 ON 승인은 실전(live) 프로필 전용입니다 — $env:STOCKKING_ACCOUNT = "live"')


def approve(operator: str, day: date | None = None, path: Path | None = None) -> dict:
    _require_live()
    if operator != APPROVER:
        raise ValueError(f"운용 ON 승인은 {APPROVER}만 할 수 있습니다(--operator {APPROVER})")
    d = (day or date.today()).isoformat()
    st = _load(path)
    if not any(a["date"] == d for a in st["approvals"]):
        st["approvals"].append({"date": d, "operator": operator, "ts": datetime.now().isoformat(timespec="seconds")})
        _save(st, path)
    return st


def record_incident(kind: str, note: str = "", day: date | None = None, path: Path | None = None) -> dict:
    """장애(오류 정지·대사 불일치·잔량 경보 등)·한도 도달 기록. 첫 1주 안이면 자동 시작 전환을 보류시킨다."""
    _require_live()
    st = _load(path)
    st["incidents"].append({"date": (day or date.today()).isoformat(), "kind": kind, "note": note,
                            "ts": datetime.now().isoformat(timespec="seconds")})
    _save(st, path)
    return st


def confirm_transition(operator: str, path: Path | None = None) -> dict:
    _require_live()
    if not operator:
        raise ValueError("확인자(--operator)를 기록해야 합니다(총괄 확인)")
    st = _load(path)
    st["transition_confirmed"] = {"operator": operator, "ts": datetime.now().isoformat(timespec="seconds")}
    _save(st, path)
    return st


@dataclass
class StartDecision:
    start: bool
    mode: str                                   # approved | auto | blocked
    reasons: list[str] = field(default_factory=list)
    notify: bool = False                        # 대표에게 승인 요청 알림 필요


def run_days_before(st: dict, today: str) -> list[str]:
    """오늘 전에 승인받아 운용한 날(첫 1주 판정용)."""
    return sorted({a["date"] for a in st["approvals"] if a["date"] < today})


def transition_hold(st: dict, today: str) -> str | None:
    approved = sorted({a["date"] for a in st["approvals"]})
    cutoff = approved[FIRST_WEEK_DAYS - 1] if len(approved) >= FIRST_WEEK_DAYS else today   # 첫 1주 마지막 날
    hits = [i for i in st["incidents"] if i["date"] <= cutoff]
    if hits and not st.get("transition_confirmed"):
        return f"첫 1주 장애·한도 도달 {len(hits)}건({', '.join(sorted({h['kind'] for h in hits}))}) — 총괄 확인 전까지 매일 승인"
    return None


def decide(preconditions: list[tuple[str, bool, str]], today: date | None = None, path: Path | None = None) -> StartDecision:
    """preconditions: (이름, 통과?, 설명) — gather_preconditions() 결과."""
    st = _load(path)
    d = (today or date.today()).isoformat()
    failed = [f"{n}: {why}" for n, ok, why in preconditions if not ok]
    approved_today = any(a["date"] == d for a in st["approvals"])
    days = run_days_before(st, d)
    hold = transition_hold(st, d)
    needs_approval = len(days) < FIRST_WEEK_DAYS or hold is not None
    if needs_approval and not approved_today:
        why = hold or f"첫 1주 {len(days) + 1}/{FIRST_WEEK_DAYS}일차 — 대표의 오늘 운용 ON 승인 필요"
        return StartDecision(False, "blocked", [why] + failed, notify=True)
    if failed:
        return StartDecision(False, "blocked", ["시작 전 조건 미충족"] + failed, notify=True)
    return StartDecision(True, "approved" if needs_approval else "auto",
                         [f"{'승인' if needs_approval else '자동 시작'} ({len(days) + 1}거래일째)"])


def gather_preconditions(today: date | None = None) -> list[tuple[str, bool, str]]:
    """시작 전 조건(D-060). 각 항목은 이미 있는 점검·파일을 읽기만 한다."""
    from ..paths import kill_all_file
    from ..risk import KillSwitch
    from .common import journal_dir
    from .recovery import scan_journal, startup_blockers
    out = []
    ks = KillSwitch()
    blockers = startup_blockers(scan_journal(sorted(journal_dir().glob("*.jsonl"))), ks)
    out.append(("startup_check", not blockers, "; ".join(blockers) or "통과"))
    out.append(("킬스위치·KILL_ALL", not ks.is_tripped(), ks.reason() or "꺼짐"))
    led = sorted((var_root() / "reconcile").glob("ledger_*.json"))
    if led:
        last = json.loads(led[-1].read_text(encoding="utf-8"))
        out.append(("전일 대사·마감", last.get("recon_status") in ("OK", "RESOLVED"),
                    f"{last.get('date')} {last.get('recon_status')}"))
    else:
        out.append(("전일 대사·마감", True, "기록 없음(첫날)"))
    d = (today or date.today()).strftime("%Y%m%d")
    alerts = [p.name for p in var_root().glob("ALERT_*")] + \
        [p.name for p in (var_root() / "intraday").glob("HALT_*") if p.stem.split("_")[-1] >= d]
    out.append(("미해결 경보(15:20 잔량·ALERT·DAY_HALT 다음 날 차단)", not alerts, ", ".join(alerts) or "없음"))
    stop = var_root() / "FINAL_STOP"
    out.append(("최종 손절(−20%) 상태", not stop.exists(), "발동 — 시스템 정지(D-016)" if stop.exists() else "정상"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--status", action="store_true")
    g.add_argument("--approve", action="store_true")
    g.add_argument("--check", action="store_true")
    g.add_argument("--record-incident", metavar="KIND")
    g.add_argument("--confirm-transition", action="store_true")
    ap.add_argument("--operator", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    _require_live()
    if a.approve:
        approve(a.operator)
        print(f"{date.today()} 운용 ON 승인 기록 ({a.operator})")
    elif a.record_incident:
        record_incident(a.record_incident, a.note)
        print(f"사건 기록: {a.record_incident} {a.note}")
    elif a.confirm_transition:
        confirm_transition(a.operator)
        print(f"자동 시작 전환 확인 기록 ({a.operator})")
    st = _load()
    dec = decide(gather_preconditions())
    days = run_days_before(st, date.today().isoformat())
    print(f"운용 {len(days)}거래일 완료 · 오늘 승인 {'있음' if any(x['date'] == date.today().isoformat() for x in st['approvals']) else '없음'}"
          f" · 사건 {len(st['incidents'])}건 · 전환 확인 {'있음' if st.get('transition_confirmed') else '없음'}")
    print(("시작 가능: " if dec.start else "시작 안 함: ") + " | ".join(dec.reasons))
    if dec.notify:
        print("  → 대표에게 승인 요청 알림(텔레그램은 알림 코드 구현 후 자동 전송)")
    return 0 if (dec.start or not a.check) else 1


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
