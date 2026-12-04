"""백테스트용 국내 1분봉 로더 (DATA_DICTIONARY §7-1 시간대 규칙).

원본(clean/minute_kr)은 그대로 두고, 읽을 때 `session` 열을 붙이고 시간외를 거른다.
- CONTINUOUS    : 09:00 ≤ 봉 시작 < 15:20  (정규장 연속매매)
- CLOSE_AUCTION : 15:20 ≤ 봉 시작 < 15:40  (장 마감 동시호가 체결 봉, 실측 15:32:00 1개)
- AFTER_HOURS   : 15:40 이후               (시간외, 기본 제외)
- PRE_OPEN      : 09:00 이전               (기본 제외)
"""

from __future__ import annotations

import csv
import gzip
from datetime import date
from pathlib import Path

INT_FIELDS = ("open", "high", "low", "close", "volume", "cum_value")


def effective_volume(r: dict) -> int:
    """봉 거래량. **기준: volume 칸이 곧 전략·백테스트·대조용 거래량**(프로그램팀 a382bfd, 12/4 합의).
    rt 봉의 volume은 이미 누적거래량 차분(받은 체결 + 서버 미전송분)이고, 받은 체결 합 = volume − missed_volume.
    REST 봉은 volume 그대로. → 여기서 missed_volume을 더하지 않는다(이중 합산 방지)."""
    return int(r["volume"])


def received_volume(r: dict) -> int | None:
    mv = str(r.get("missed_volume", "") or "").strip()
    return int(r["volume"]) - int(float(mv)) if mv else None


def session_of(t: str) -> str:
    if t < "09:00:00":
        return "PRE_OPEN"
    if t < "15:20:00":
        return "CONTINUOUS"
    if t < "15:40:00":
        return "CLOSE_AUCTION"
    return "AFTER_HOURS"


def load_minute(root: Path, symbol: str, start: date, end: date,
                sessions: tuple[str, ...] = ("CONTINUOUS", "CLOSE_AUCTION")) -> list[dict]:
    base = root / "clean" / "minute_kr"
    out: list[dict] = []
    for d in sorted(base.glob("date=*")):
        ds = d.name.split("=", 1)[1]
        if not (start.isoformat() <= ds <= end.isoformat()):
            continue
        f = d / f"{symbol}.csv.gz"
        if not f.exists():
            continue
        prev_cum = 0
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                row = {**r, **{k: int(r[k]) for k in INT_FIELDS if r.get(k) not in (None, "")}}
                if str(r.get("missed_volume", "") or "").strip():
                    row["volume_received"] = received_volume(r)
                row["session"] = session_of(r["time"])
                cum = row.get("cum_value")
                if isinstance(cum, int):
                    row["value"] = max(0, cum - prev_cum)  # 분당 거래대금 = 누적 차분
                    prev_cum = cum
                else:                                       # 실시간 재집계(rt) 등 cum_value 빈 값: 거래대금 미상
                    row["cum_value"], row["value"] = None, None
                if row["session"] in sessions:
                    out.append(row)
    return out
