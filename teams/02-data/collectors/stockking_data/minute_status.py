"""국내 1분봉 적재 현황 점검 (D-007 데이트레이딩 최우선, 총괄 11/30 요청 ①).

<data_root>/clean/minute_kr/date=YYYY-MM-DD/ 를 훑어
- 적재된 날짜 범위, 거래일 수, 빠진 평일(휴장 표식 없음)
- 날짜별: 대상 종목 수(_done), 파일 수, 빈 종목(정지·상폐 등), 종목당 봉 수 중앙값, 부족 종목(중앙값의 90% 미만)
- 전체 결측률 = (빈 종목 + 부족 종목) / 대상 종목
"""

from __future__ import annotations

import gzip
from datetime import date, timedelta
from pathlib import Path
from statistics import median


def _rows(p: Path) -> tuple[int, bool]:
    """(봉 수, 장 마감 동시호가 봉(15:20~15:40 미만) 있음)"""
    n, auction = 0, False
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        next(fh, None)
        for line in fh:
            n += 1
            t = line.split(",")[2] if line.count(",") >= 2 else ""
            if "15:20:00" <= t < "15:40:00":
                auction = True
    return n, auction


def scan(root: Path) -> dict:
    base = root / "clean" / "minute_kr"
    days = sorted(d for d in base.glob("date=*") if d.is_dir()) if base.exists() else []
    reg = root / "registry" / "kr_symbols.txt"
    out: dict = {"data_root": str(root), "registry_symbols": len(reg.read_text(encoding="utf-8").split()) if reg.exists() else 0,
                 "days": []}
    seen, holidays = set(), set()
    tot_target = tot_bad = 0
    for d in days:
        ds = d.name.split("=", 1)[1]
        seen.add(ds)
        if (d / "_HOLIDAY").exists():
            holidays.add(ds)
            continue
        done = set((d / "_done.txt").read_text(encoding="utf-8").split()) if (d / "_done.txt").exists() else set()
        info = {f.name[:-7]: _rows(f) for f in d.glob("*.csv.gz")}
        counts = {k: v[0] for k, v in info.items()}
        no_auc = sorted(k for k, v in info.items() if not v[1])
        med = median(counts.values()) if counts else 0
        short = sorted(s for s, n in counts.items() if n < 0.9 * med)
        empty = sorted(done - set(counts))
        target = len(done | set(counts))
        tot_target += target
        tot_bad += len(short) + len(empty)
        out["days"].append({"date": ds, "target": target, "files": len(counts), "empty": len(empty), "short": len(short),
                            "median_bars": med, "complete": target > 0 and len(done) >= target,
                            "no_auction": len(no_auc), "no_auction_sample": no_auc[:10],
                            "empty_sample": empty[:10], "short_sample": short[:10]})
    trading = [x["date"] for x in out["days"]]
    if seen:
        first, last = date.fromisoformat(min(seen)), date.fromisoformat(max(seen))
        gaps, d = [], first
        while d <= last:
            if d.weekday() < 5 and d.isoformat() not in seen:
                gaps.append(d.isoformat())
            d += timedelta(days=1)
        out.update({"first": first.isoformat(), "last": last.isoformat(), "trading_days": len(trading),
                    "holidays": sorted(holidays), "missing_weekdays": gaps})
    out["missing_rate_pct"] = round(tot_bad / tot_target * 100, 2) if tot_target else None
    return out
