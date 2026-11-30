"""일봉(bars.csv) 점검 — 11/30 005930 종가 오류(189,200 vs 공식 191,700) 원인·범위 조사용.

1) 겹침 비교: 같은 날짜 행을 두 bars.csv에서 비교 (예: 11/27 파일의 11/27 행 vs 11/30 파일의 11/27 행).
   당일 행만 나중에 바뀌면 → "조회 당일 행이 잠정값" 가설.
2) KRX 분봉 대조: 특정 날짜 일봉 vs clean/minute_kr 분봉으로 만든 KRX 일봉(동시호가 종가, 누적 거래대금).
"""

from __future__ import annotations

import csv
import gzip
from datetime import date
from pathlib import Path

FIELDS = ("open", "high", "low", "close", "volume", "value")


def _load(p: Path) -> dict[tuple[str, str], dict]:
    with p.open(encoding="utf-8") as fh:
        return {(r["date"], r["symbol"]): r for r in csv.DictReader(fh)}


def _summ(n: int, diffs: list[dict], field_counts: dict[str, int]) -> str:
    fc = ", ".join(f"{k} {v}" for k, v in field_counts.items() if v)
    return f"비교 {n}행, 불일치 {len(diffs)}행 ({len(diffs) / n * 100 if n else 0:.1f}%){' — ' + fc if fc else ''}"


def audit(bars: Path, other: Path | None, minute_date: date | None, root: Path | None) -> dict:
    from .s02_inputs import krx_bar_from_minutes
    a = _load(bars)
    out: dict = {"bars": str(bars)}
    if other:
        b = _load(other)
        keys = sorted(set(a) & set(b))
        diffs, fc = [], {k: 0 for k in FIELDS}
        by_date: dict[str, int] = {}
        for k in keys:
            d = [f for f in FIELDS if str(a[k][f]) != str(b[k][f])]
            if d:
                for f in d:
                    fc[f] += 1
                by_date[k[0]] = by_date.get(k[0], 0) + 1
                if len(diffs) < 30:
                    diffs.append({"date": k[0], "symbol": k[1], "fields": d,
                                  "this": {f: a[k][f] for f in d}, "other": {f: b[k][f] for f in d}})
        n_diff = sum(by_date.values())
        out["overlap"] = {"other": str(other), "rows": len(keys), "diff_rows": n_diff, "diff_by_date": by_date,
                          "field_counts": fc, "samples": diffs,
                          "summary": _summ(len(keys), [None] * n_diff, fc) + f" / 날짜별 {by_date}"}
    if minute_date and root:
        t = minute_date.isoformat()
        mdir = root / "clean" / "minute_kr" / f"date={t}"
        diffs, fc, n = [], {k: 0 for k in FIELDS}, 0
        for (d, s), r in sorted(a.items()):
            if d != t:
                continue
            f = mdir / f"{s}.csv.gz"
            if not f.exists():
                continue
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                kb = krx_bar_from_minutes(list(csv.DictReader(fh)))
            if not kb:
                continue
            n += 1
            dd = [k for k in FIELDS if kb.get(k) is not None and int(float(r[k])) != kb[k]]
            for k in dd:
                fc[k] += 1
            if dd:
                diffs.append({"symbol": s, "fields": dd, "bars": {k: r[k] for k in dd}, "krx_minute": {k: kb[k] for k in dd},
                              "close_gap_pct": round((int(float(r["close"])) / kb["close"] - 1) * 100, 3)})
        out["minute"] = {"date": t, "rows": n, "diff_rows": len(diffs), "field_counts": fc, "samples": diffs[:30],
                         "summary": _summ(n, diffs, fc)}
    return out
