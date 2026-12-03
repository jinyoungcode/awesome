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

from .minute_loader import session_of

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


def reconcile_day(root: Path, day: str) -> dict:
    rest_dir = root / "clean" / "minute_kr" / f"date={day}"
    rt_dir = root / "clean" / "minute_kr_rt" / f"date={day}"
    syms = sorted({f.name[:-7] for f in rt_dir.glob("*.csv.gz")}) if rt_dir.exists() else []
    out = {"date": day, "symbols": len(syms), "detail": [], "totals": {"bars_rest": 0, "rt_missing": 0, "rt_extra": 0,
                                                                         "price_diff": 0, "volume_diff": 0}}
    for s in syms:
        rest, rt = _read(rest_dir / f"{s}.csv.gz"), _read(rt_dir / f"{s}.csv.gz")
        if not rest:
            out["detail"].append({"symbol": s, "note": "REST 분봉 없음(적재 전)"})
            continue
        miss = sorted(set(rest) - set(rt))
        extra = sorted(set(rt) - set(rest))
        pdiff, vdiff = [], []
        for t in sorted(set(rest) & set(rt)):
            a, b = rest[t], rt[t]
            if any(int(a[k]) != int(b[k]) for k in PRICE):
                pdiff.append(t)
            va, vb = int(a["volume"]), int(b["volume"])
            if va and abs(vb - va) / va > VOL_TOL:
                vdiff.append(t)
        t = out["totals"]
        t["bars_rest"] += len(rest); t["rt_missing"] += len(miss); t["rt_extra"] += len(extra)
        t["price_diff"] += len(pdiff); t["volume_diff"] += len(vdiff)
        out["detail"].append({"symbol": s, "bars_rest": len(rest), "rt_missing": len(miss), "rt_extra": len(extra),
                              "price_diff": len(pdiff), "volume_diff": len(vdiff),
                              "samples": {"missing": miss[:5], "price": pdiff[:5], "volume": vdiff[:5]}})
    br = out["totals"]["bars_rest"]
    out["match_rate_pct"] = round((br - out["totals"]["rt_missing"] - out["totals"]["price_diff"]) / br * 100, 2) if br else None
    return out
