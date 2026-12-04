"""실시간 재집계 분봉(minute_kr_rt, 프로그램팀 러너) ↔ REST 분봉(minute_kr, 자료팀) 대조 (자료팀 담당, 설계 §8.2).

같은 스키마(date,symbol,time,open,high,low,close,volume,cum_value), 시각 = 봉 시작.
대상은 CONTINUOUS(09:00~15:19)와 CLOSE_AUCTION. 시간외는 비교하지 않는다.
판정:
- rt_missing : REST에는 있는데 rt에 없는 봉 (웹소켓 끊김·구독 누락)
- rt_extra   : rt에만 있는 봉
- price_diff : OHLC 중 하나라도 다름 (호가단위 정확 일치 기대)
- volume_diff: 거래량 차이 > VOL_TOL (체결 누락 의심)
"""

from __future__ import annotations

import csv
import gzip
from pathlib import Path

from .minute_loader import effective_volume, session_of

VOL_TOL = 0.01
PRICE = ("open", "high", "low", "close")


AUCTION_KEY = "CLOSE_AUCTION"


def _read(f: Path) -> dict[str, dict]:
    """연속매매 봉은 시각으로, 장 마감 동시호가 봉은 시각과 상관없이 하나의 키(CLOSE_AUCTION)로 맞춘다.
    (12/3 실측: REST는 15:32:00, 실시간 재집계는 15:30:00으로 표기 — 같은 체결)"""
    if not f.exists():
        return {}
    out: dict[str, dict] = {}
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            ss = session_of(r["time"])
            if ss == "CONTINUOUS":
                out[r["time"]] = r
            elif ss == "CLOSE_AUCTION":
                out[AUCTION_KEY] = r
    return out


def _kind(t: str) -> str:
    if t == AUCTION_KEY:
        return "auction"
    if t == "09:00:00":
        return "open"
    return "on_hour" if t.endswith(":00:00") else "other"


def reconcile_day(root: Path, day: str, full: bool = False, rt_folder: str = "minute_kr_rt") -> dict:
    rest_dir = root / "clean" / "minute_kr" / f"date={day}"
    rt_dir = root / "clean" / rt_folder / f"date={day}"
    syms = sorted({f.name[:-7] for f in rt_dir.glob("*.csv.gz")}) if rt_dir.exists() else []
    out = {"date": day, "symbols": len(syms), "detail": [], "totals": {"bars_rest": 0, "rt_missing": 0, "rt_extra": 0,
                                                                         "price_diff": 0, "volume_diff": 0},
           "by_kind": {k: {"price_diff": 0, "volume_diff": 0, "rt_lower": 0, "rt_higher": 0}
                       for k in ("open", "on_hour", "auction", "other")}}
    cap = None if full else 5
    for s in syms:
        rest, rt = _read(rest_dir / f"{s}.csv.gz"), _read(rt_dir / f"{s}.csv.gz")
        if not rest:
            out["detail"].append({"symbol": s, "note": "REST 분봉 없음(적재 전)"})
            continue
        # 러너 기록 시작 전(예: 12/4 09:15 시작) 구간은 비교에서 빼고 따로 센다
        rt_times = sorted(k for k in rt if k != AUCTION_KEY)
        start = rt_times[0] if rt_times else None
        # 장중에 기록이 시작됐으면(첫 rt 봉 > 09:00) 첫 봉은 분 중간부터라 부분 봉 → 시작 전 구간과 함께 제외
        late = bool(start) and start > "09:00:00"
        before = [k for k in rest if late and k != AUCTION_KEY and k <= start]
        if late:
            rt.pop(start, None)
        for k in before:
            rest.pop(k)
        out["totals"].setdefault("before_rt_start", 0)
        out["totals"]["before_rt_start"] += len(before)
        miss = sorted(set(rest) - set(rt))
        extra = sorted(set(rt) - set(rest))
        pdiff, vdiff = [], []
        inc = {t for t, r in rt.items() if str(r.get("incomplete", "")).strip() in ("1", "True", "true")}
        for t in sorted(set(rest) & set(rt)):
            if t in inc:
                c = out["totals"].setdefault("incomplete_bars", {"bars": 0, "price_diff": 0, "volume_diff": 0})
                c["bars"] += 1
                a, b = rest[t], rt[t]
                c["price_diff"] += int(any(int(a[k]) != int(b[k]) for k in PRICE))
                va, vb = effective_volume(a), effective_volume(b)
                c["volume_diff"] += int(bool(va) and abs(vb - va) / va > VOL_TOL)
                continue
            a, b = rest[t], rt[t]
            kd = out["by_kind"][_kind(t)]
            if any(int(a[k]) != int(b[k]) for k in PRICE):
                pdiff.append(t)
                kd["price_diff"] += 1
            va, vb = effective_volume(a), effective_volume(b)   # volume 칸 그대로(rt는 이미 누적 차분, a382bfd)
            if va and abs(vb - va) / va > VOL_TOL:
                vdiff.append({"time": t, "rest": va, "rt": vb})
                kd["volume_diff"] += 1
                kd["rt_lower" if vb < va else "rt_higher"] += 1
        t = out["totals"]
        t["bars_rest"] += len(rest); t["rt_missing"] += len(miss); t["rt_extra"] += len(extra)
        t["price_diff"] += len(pdiff); t["volume_diff"] += len(vdiff)
        out["detail"].append({"symbol": s, "bars_rest": len(rest), "rt_missing": len(miss), "rt_extra": len(extra),
                              "price_diff": len(pdiff), "volume_diff": len(vdiff),
                              "samples": {"missing": miss[:cap], "price": pdiff[:cap], "volume": vdiff[:cap]}})
    nb = {"open": 1, "on_hour": 6, "auction": 1}
    out["note"] = ("by_kind: open=09:00 봉, on_hour=10~15시 정각 봉(하루 6개), auction=동시호가, other=나머지. "
                   "정각·시가 봉은 하루 봉의 약 2%뿐이므로 불일치가 몰리면 정각 끊김·시가 단일가 처리 차이를 의심")
    inc = out["totals"].get("incomplete_bars", {"bars": 0})
    br_c = out["totals"]["bars_rest"] - inc["bars"]
    out["match_rate_complete_pct"] = (round((br_c - out["totals"]["rt_missing"] - out["totals"]["price_diff"]) / br_c * 100, 2)
                                      if br_c > 0 else None)
    br = out["totals"]["bars_rest"]
    all_bad = out["totals"]["rt_missing"] + out["totals"]["price_diff"] + inc.get("price_diff", 0)
    out["match_rate_pct"] = round((br - all_bad) / br * 100, 2) if br else None
    return out
