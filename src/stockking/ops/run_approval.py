"""실전 운용 자동 시작과 사건 확인 (D-012 → D-060 → D-062). live 프로필 전용.

    $env:STOCKKING_ACCOUNT = "live"
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --status
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --check                           # 시작 가능 여부(종료코드 0/1)
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --record-incident limit_hit --note "일중 -5%"
    .\\.venv\\Scripts\\python.exe -m stockking.ops.run_approval --confirm --operator 대표          # 사건 확인 → 다음 자동 시작 재개

규칙(D-062, 2026-12-04 대표 결정 — D-060 의 첫 5거래일 ON 승인 폐지):
- 실전 첫날부터 자동 시작(auto_start). 대표의 매일 ON 승인은 없다.
- 시작 전 조건(startup_check, 전일 대사, 킬스위치·KILL_ALL, DAY_HALT·15:20 잔량·ALERT, 최종 손절)은 그대로 검사 →
  하나라도 걸리면 시작하지 않고 대표에게 알림.
- 실계좌 사건(장애·한도 도달)이 기록되면 대표가 확인(--confirm --operator 대표)할 때까지 다음 자동 시작을 멈춘다.
  (D-060 의 '첫 주 사건 시 전환 보류'는 없앰 — 기간과 무관하게 미확인 사건이 있으면 멈춤)
- OFF 는 기존 킬스위치 명령(kill_all --trip, 계좌 KILL_SWITCH) 그대로 — 켜져 있으면 시작 전 조건에서 막힌다.
- L_TECH 1회차는 실행 직전·직후 대표 알림(L_TECH 명령에서 first_run_notice 로 판단).
상태 파일: var\\live\\run_approval.json (사건·확인 기록, append 성격으로만 갱신)
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from ..config import account_profile
from ..paths import var_root

CONFIRMER = "대표"


def state_path() -> Path:
    return var_root() / "run_approval.json"


def _load(path: Path | None = None) -> dict:
    p = path or state_path()
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    st.setdefault("incidents", [])
    st.setdefault("confirmations", [])
    st.setdefault("runs", [])
    st["decision"] = "D-062"
    return st


def _save(st: dict, path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _require_live() -> None:
    if account_profile() != "live":
        raise PermissionError('실전 운용 시작 판단은 실전(live) 프로필 전용입니다 — $env:STOCKKING_ACCOUNT = "live"')


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def record_incident(kind: str, note: str = "", day: date | None = None, path: Path | None = None) -> dict:
    """실계좌 사건(오류 정지·대사 불일치·잔량 경보·한도 도달 등). 대표 확인 전까지 다음 자동 시작을 멈춘다."""
    _require_live()
    st = _load(path)
    st["incidents"].append({"id": len(st["incidents"]) + 1, "date": (day or date.today()).isoformat(), "kind": kind,
                            "note": note, "ts": _now(), "confirmed": None})
    _save(st, path)
    return st


def confirm(operator: str, note: str = "", path: Path | None = None) -> dict:
    """미확인 사건 전부를 대표 확인으로 닫는다 → 다음 자동 시작 재개(시작 전 조건은 따로 검사)."""
    _require_live()
    if operator != CONFIRMER:
        raise ValueError(f"사건 확인은 {CONFIRMER}만 할 수 있습니다(--operator {CONFIRMER})")
    st = _load(path)
    ids = [i.get("id") for i in st["incidents"] if not i.get("confirmed")]
    for i in st["incidents"]:
        if not i.get("confirmed"):
            i["confirmed"] = {"operator": operator, "ts": _now()}
    st["confirmations"].append({"operator": operator, "ts": _now(), "incident_ids": ids, "note": note})
    _save(st, path)
    return st


def open_incidents(st: dict) -> list[dict]:
    return [i for i in st["incidents"] if not i.get("confirmed")]


def record_run(kind: str, day: date | None = None, path: Path | None = None) -> dict:
    """실제 실전 실행 기록(예: L_TECH). 1회차 알림 판단에 쓴다."""
    _require_live()
    st = _load(path)
    st["runs"].append({"kind": kind, "date": (day or date.today()).isoformat(), "ts": _now()})
    _save(st, path)
    return st


def first_run_notice(kind: str, path: Path | None = None) -> bool:
    """D-062: 이 종류(L_TECH 등)의 첫 실행이면 True → 실행 직전·직후 대표 알림."""
    return not any(r["kind"] == kind for r in _load(path)["runs"])


def derisk_notice(equity: int, peak_equity: int | None, day: date | None = None, path: Path | None = None) -> str | None:
    """D-016·D-028 + 리스크실 12/4: 최고점 −15% 는 시작을 막지 않고 사이징 0.5배만. 처음 도달한 날 대표에게 정보 알림 1회.
    −15% 위로 회복하면 표시를 지워, 다시 내려가면 그날 한 번 더 알린다. 알릴 문구(또는 None)를 돌려준다."""
    from ..risk.stages import DERISK_MULTIPLIER, size_multiplier
    st = _load(path)
    d = (day or date.today()).isoformat()
    if size_multiplier(equity, peak_equity) == DERISK_MULTIPLIER:
        if st.get("derisk_since"):
            return None
        st["derisk_since"] = d
        _save(st, path)
        dd = (peak_equity - equity) / peak_equity
        return (f"[정보] 실계좌 평가액 {equity:,}원 — 최고점 {peak_equity:,}원 대비 −{dd:.1%}. "
                f"D-016 에 따라 오늘부터 매매 규모 50% 축소(시작은 계속). 정지 기준은 원금 −20%.")
    if st.get("derisk_since"):
        st["derisk_since"] = None
        _save(st, path)
    return None


@dataclass
class StartDecision:
    start: bool
    mode: str                                   # auto | blocked
    reasons: list[str] = field(default_factory=list)
    notify: bool = False                        # 대표에게 알림 필요


def decide(preconditions: list[tuple[str, bool, str]], today: date | None = None, path: Path | None = None) -> StartDecision:
    """preconditions: (이름, 통과?, 설명) — gather_preconditions() 결과."""
    st = _load(path)
    failed = [f"{n}: {why}" for n, ok, why in preconditions if not ok]
    pending = open_incidents(st)
    reasons = []
    if pending:
        kinds = ", ".join(sorted({i["kind"] for i in pending}))
        reasons.append(f"실계좌 사건 {len(pending)}건({kinds}) 대표 확인 전 — 자동 시작 멈춤(--confirm --operator 대표)")
    if failed:
        reasons += ["시작 전 조건 미충족"] + failed
    if reasons:
        return StartDecision(False, "blocked", reasons, notify=True)
    return StartDecision(True, "auto", [f"자동 시작 ({(today or date.today()).isoformat()})"])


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
    g.add_argument("--check", action="store_true")
    g.add_argument("--record-incident", metavar="KIND")
    g.add_argument("--confirm", action="store_true", help="미확인 사건을 대표 확인으로 닫음")
    g.add_argument("--approve", action="store_true", help=argparse.SUPPRESS)          # D-060 → D-062 폐지
    ap.add_argument("--operator", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    _require_live()
    if a.approve:
        print("D-062: 매일 운용 ON 승인은 없어졌습니다(첫날부터 자동 시작). 사건 확인은 --confirm --operator 대표")
        return 2
    if a.record_incident:
        record_incident(a.record_incident, a.note)
        print(f"사건 기록: {a.record_incident} {a.note} — 대표 확인 전까지 다음 자동 시작 멈춤")
    elif a.confirm:
        st = confirm(a.operator, a.note)
        print(f"사건 확인 기록 ({a.operator}): {len(st['confirmations'][-1]['incident_ids'])}건")
    st = _load()
    dec = decide(gather_preconditions())
    print(f"사건 {len(st['incidents'])}건 · 미확인 {len(open_incidents(st))}건 · 실전 실행 {len(st['runs'])}회")
    print(("시작 가능: " if dec.start else "시작 안 함: ") + " | ".join(dec.reasons))
    if dec.notify:
        print("  → 대표에게 알림(텔레그램은 알림 코드 구현 후 자동 전송)")
    return 0 if (dec.start or not a.check) else 1


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
