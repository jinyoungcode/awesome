"""실시간 원본(raw/kis_ws_kr) 재집계로 rt 거래량 부족 원인 가르기 (12/3 rt 적음 103건).

원본 파일의 각 줄에서 `0|H0STCNT0|NNN|필드^필드^...` 를 찾아(JSON 안에 있어도 됨) 체결을 직접 꺼낸다.
H0STCNT0 필드(공식 예제 기준, ⚠ 대조 필요): [0] 종목코드 [1] 체결시각 HHMMSS [2] 현재가 ... [12] 체결거래량 [13] 누적거래량
한 메시지 = NNN건 × (필드 수 ÷ NNN)

비교 (REST 분봉 거래량 기준, 연속매매·정각·시가 봉):
- A: 체결시각(필드1) 기준으로 체결거래량 합계  → REST와 같으면 '원본은 완전, 러너 집계가 늦게 온 체결을 버림'
- B: 분마다 마지막 누적거래량 차분             → A < B 이면 '서버가 일부 체결을 보내지 않음(누적량은 앞서 감)'
- rt: 러너가 만든 봉(minute_kr_rt)
"""

from __future__ import annotations

import csv
import gzip
import re
from pathlib import Path

from .minute_loader import session_of

PAT = re.compile(r"0\|H0STCNT0\|(\d{3})\|([^\"\s\\\\]+)")
F_SYM, F_TIME, F_VOL, F_ACML = 0, 1, 12, 13


def _open(p: Path):
    return gzip.open(p, "rt", encoding="utf-8", errors="replace") if p.suffix == ".gz" else p.open(encoding="utf-8", errors="replace")


def parse_raw(files: list[Path], symbols: set[str] | None = None) -> tuple[dict, dict]:
    """(체결 합계 {(sym, 'HH:MM:00'): vol}, 분 마지막 누적량 {(sym, 'HH:MM:00'): acml}), 통계"""
    vol: dict = {}
    acml: dict = {}
    stats = {"messages": 0, "ticks": 0, "bad_layout": 0}
    for f in files:
        with _open(f) as fh:
            for line in fh:
                for m in PAT.finditer(line):
                    n = int(m.group(1))
                    fields = m.group(2).split("^")
                    stats["messages"] += 1
                    if n <= 0 or len(fields) % n:
                        stats["bad_layout"] += 1
                        continue
                    per = len(fields) // n
                    for i in range(n):
                        rec = fields[i * per:(i + 1) * per]
                        try:
                            sym, hhmmss, v, ac = rec[F_SYM], rec[F_TIME], int(rec[F_VOL]), int(rec[F_ACML])
                        except (IndexError, ValueError):
                            stats["bad_layout"] += 1
                            continue
                        if symbols and sym not in symbols:
                            continue
                        stats["ticks"] += 1
                        k = (sym, f"{hhmmss[:2]}:{hhmmss[2:4]}:00")
                        vol[k] = vol.get(k, 0) + v
                        acml[k] = max(acml.get(k, 0), ac)
    return {"vol": vol, "acml": acml}, stats


def _read_minutes(f: Path) -> dict[str, int]:
    if not f.exists():
        return {}
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        return {r["time"]: int(r["volume"]) for r in csv.DictReader(fh) if session_of(r["time"]) == "CONTINUOUS"}


def compare(root: Path, day: str, raw_files: list[Path]) -> dict:
    rt_dir = root / "clean" / "minute_kr_rt" / f"date={day}"
    syms = {f.name[:-7] for f in rt_dir.glob("*.csv.gz")}
    agg, stats = parse_raw(raw_files, syms)
    res = {"date": day, "raw_files": len(raw_files), **stats, "symbols": len(syms),
           "bars": 0, "A_eq_rest": 0, "A_lt_rest": 0, "A_gt_rest": 0, "rt_eq_A": 0, "rt_lt_A": 0,
           "B_eq_rest": 0, "samples": []}
    for s in sorted(syms):
        rest = _read_minutes(root / "clean" / "minute_kr" / f"date={day}" / f"{s}.csv.gz")
        rt = _read_minutes(rt_dir / f"{s}.csv.gz")
        times = sorted(rest)
        prev_acml = None
        for t in times:
            a = agg["vol"].get((s, t), 0)
            ac = agg["acml"].get((s, t))
            b = (ac - prev_acml) if (ac is not None and prev_acml is not None) else None
            if ac is not None:
                prev_acml = ac
            r = rest[t]
            res["bars"] += 1
            res["A_eq_rest" if a == r else ("A_lt_rest" if a < r else "A_gt_rest")] += 1
            if t in rt:
                if rt[t] == a:
                    res["rt_eq_A"] += 1
                elif rt[t] < a:
                    res["rt_lt_A"] += 1
            if b is not None and b == r:
                res["B_eq_rest"] += 1
            if a != r and len(res["samples"]) < 40:
                res["samples"].append({"symbol": s, "time": t, "rest": r, "A_ticks": a, "B_acml_diff": b, "rt": rt.get(t)})
    res["verdict"] = (
        "원본 체결 합계(A)가 REST와 대부분 같음 → 러너 집계가 체결을 버림(늦게 온 체결·봉 마감 시점 등)"
        if res["bars"] and res["A_eq_rest"] / res["bars"] > 0.99 else
        "원본 체결 합계(A)도 REST보다 적음 → 서버가 일부 체결을 보내지 않거나(끊김 등) 필드 배치가 다름 — B(누적량 차분)와 비교")
    return res
