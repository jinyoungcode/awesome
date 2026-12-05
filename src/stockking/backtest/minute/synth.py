"""합성 분봉 생성 (테스트·대표 PC 자가 점검용). 실제 시장 데이터가 아니다.

자료팀 `clean/minute_kr` 과 같은 폴더·열 형식으로 쓴다: date=YYYY-MM-DD/<종목>.csv.gz
열 date,symbol,time,open,high,low,close,volume,cum_value (+ 15:32 동시호가 봉 1개)
"""

from __future__ import annotations

import csv
import gzip
import random
from datetime import date, timedelta
from pathlib import Path

from ...krx import tick_size


def _r(p: float) -> int:
    t = tick_size(int(max(p, 1)))
    return max(t, int(round(p / t) * t))


def trading_days(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make_dataset(root: Path, n_symbols: int = 30, n_days: int = 60, start: date = date(2026, 1, 2),
                 seed: int = 7, with_index: bool = True, k200_share: float = 0.5, missing: float = 0.02) -> Path:
    rng = random.Random(seed)
    root = Path(root)
    syms = [f"{100000 + 10 * i:06d}" for i in range(n_symbols)]
    if with_index:
        syms += ["069500", "229200"]
    price = {s: rng.uniform(5_000, 80_000) for s in syms}
    base_vol = {s: rng.uniform(20_000, 200_000) for s in syms}
    days = trading_days(start, n_days)
    for d in days:
        ddir = root / "clean" / "minute_kr" / f"date={d.isoformat()}"
        ddir.mkdir(parents=True, exist_ok=True)
        mkt = rng.gauss(0, 0.004)                   # 시장 공통 드리프트(분당 아님, 하루 전체)
        for s in syms:
            hot = rng.random() < 0.12               # 그날 '움직이는 종목'
            gap = rng.gauss(0, 0.02) + (rng.choice([-1, 1]) * 0.02 if hot else 0)
            p = price[s] * (1 + gap)
            drift = (mkt + (rng.gauss(0.01, 0.03) if hot else rng.gauss(0, 0.008))) / 380
            vmul = rng.uniform(2.5, 6) if hot else rng.uniform(0.6, 1.4)
            rows, cum = [], 0
            for m in range(9 * 60, 15 * 60 + 20):
                if m > 9 * 60 and rng.random() < missing:
                    continue
                o = p
                c = o * (1 + drift + rng.gauss(0, 0.0025 if not hot else 0.004))
                h = max(o, c) * (1 + abs(rng.gauss(0, 0.0012)))
                lo = min(o, c) * (1 - abs(rng.gauss(0, 0.0012)))
                o, h, lo, c = _r(o), _r(h), _r(lo), _r(c)
                h, lo = max(h, o, c), min(lo, o, c)
                early = 3.0 if m < 9 * 60 + 15 else 1.0
                spike = 5.0 if (hot and rng.random() < 0.04) else 1.0
                if spike > 1:
                    c = _r(max(c, h) * 1.004)
                    h = max(h, c)
                v = max(1, int(base_vol[s] * vmul * early * spike * rng.uniform(0.3, 1.7) / 10))
                cum += c * v
                rows.append([d.isoformat(), s, f"{m // 60:02d}:{m % 60:02d}:00", o, h, lo, c, v, cum])
                p = c
            v = int(base_vol[s] * 3)
            cum += _r(p) * v
            rows.append([d.isoformat(), s, "15:32:00", _r(p), _r(p), _r(p), _r(p), v, cum])
            price[s] = p
            with gzip.open(ddir / f"{s}.csv.gz", "wt", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["date", "symbol", "time", "open", "high", "low", "close", "volume", "cum_value"])
                w.writerows(rows)
    cdir = root / "constituents"
    cdir.mkdir(parents=True, exist_ok=True)
    stocks = [s for s in syms if s not in ("069500", "229200")]
    k = int(len(stocks) * k200_share)
    (cdir / "kospi200.csv").write_text("종목코드,종목명\n" + "".join(f"{s},A{s}\n" for s in stocks[:k]), encoding="utf-8")
    (cdir / "kosdaq150.csv").write_text("종목코드,종목명\n" + "".join(f"{s},Q{s}\n" for s in stocks[k:]), encoding="utf-8")
    return root
