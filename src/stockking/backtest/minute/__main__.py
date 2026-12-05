"""분봉 백테스트 CLI (D-063 P1).

  python -m stockking.backtest.minute scan     --data %USERPROFILE%\\stockking-data
  python -m stockking.backtest.minute run      --strategy D01 --data %USERPROFILE%\\stockking-data
  python -m stockking.backtest.minute run      --strategy D01,D02 --fixed '{"D01":{...},"D02":{...}}'   (D 합산)
  python -m stockking.backtest.minute selftest (합성 데이터로 전 과정 점검, 시장 데이터 불필요)

결과: <out>/<전략>_<시각>/ report.md · summary_1page.md · summary.json · trades_*.csv · daily_*.csv · grid_is.csv
누적 시행 기록: <out>/trial_log.csv (지우지 말 것, EVALUATION §4-2)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from .data import prepare
from .runner import Periods, run


def default_data() -> Path:
    env = os.environ.get("STOCKKING_DATA_DIR")
    return Path(env) if env else Path.home() / "stockking-data"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m stockking.backtest.minute", description="국내 분봉 단타 백테스트 (D-063)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "run", "selftest"):
        sp = sub.add_parser(name)
        sp.add_argument("--data", type=Path, default=None, help="자료팀 데이터 루트 (기본 %%STOCKKING_DATA_DIR%% 또는 ~/stockking-data)")
        sp.add_argument("--workers", type=int, default=0, help="병렬 작업자 수 (기본: CPU 수, 최대 4)")
        sp.add_argument("--no-cache", action="store_true", help="준비 캐시를 쓰지 않고 다시 읽음")
        sp.add_argument("--constituents", type=Path, default=None, help="kospi200.csv·kosdaq150.csv 폴더 (기본 <data>/constituents)")
        if name in ("run", "selftest"):
            sp.add_argument("--strategy", default="D01", help="D01 | D02 | D01,D02 (합산)")
            sp.add_argument("--out", type=Path, default=None, help="결과 폴더 (기본 <data>/backtest_minute)")
            sp.add_argument("--bench-runs", type=int, default=1000)
            sp.add_argument("--seed", type=int, default=20261208)
            sp.add_argument("--regime-peak", default=None, help="상승/하락 경계일 YYYY-MM-DD (기본: 069500 또는 대용 지수 최고일)")
            sp.add_argument("--fixed", default=None, help='고정 파라미터 JSON (그리드 생략), 예: {"D01":{"or_minutes":15,"stop_pct":0.02,"vol_mult":1.5}}')
            sp.add_argument("--fixed-from", default=None,
                            help="결과 폴더(쉼표 구분)의 summary.json 선택 조합을 그대로 씀 — D 합산용, PowerShell 따옴표 문제 회피")
            sp.add_argument("--is-start", default=Periods.is_start)
            sp.add_argument("--is-end", default=Periods.is_end)
            sp.add_argument("--oos-start", default=Periods.oos_start)
            sp.add_argument("--oos-end", default=Periods.oos_end)
            sp.add_argument("--trial-log", type=Path, default=None)
    a = ap.parse_args(argv)
    t0 = time.time()
    workers = a.workers or min(4, os.cpu_count() or 1)

    if a.cmd == "selftest":
        from .synth import make_dataset
        tmp = Path(tempfile.mkdtemp(prefix="stockking_selftest_"))
        print(f"[selftest] 합성 데이터 생성: {tmp} (실제 시장 데이터 아님)")
        make_dataset(tmp, n_symbols=40, n_days=80, start=__import__("datetime").date(2026, 1, 2))
        a.data = tmp
        a.is_start, a.is_end, a.oos_start, a.oos_end = "2026-02-02", "2026-03-31", "2026-04-01", "2026-04-30"
        a.bench_runs = min(a.bench_runs, 200)

    data = (a.data or default_data()).expanduser()
    prep = prepare(data, workers=workers, cache=not a.no_cache, constituents=a.constituents)
    print(f"[데이터] {prep.days[0]} ~ {prep.days[-1]} {len(prep.days)}거래일, 종목 {prep.n_symbols}, 해시 {prep.data_hash}")
    for w in prep.warnings:
        print(f"  ⚠ {w}")
    if a.cmd == "scan":
        n = [len(prep.picks[d]) for d in prep.days]
        nv4 = [len(prep.picks_v4.get(d, [])) for d in prep.days]
        print(f"  관심 종목/일: 평균 {sum(n) / len(n):.1f} (V4 {sum(nv4) / len(nv4):.1f}), 0개인 날 {sum(1 for x in n if not x)}")
        print(f"  제외 사유(종목·일): {json.dumps(prep.excl, ensure_ascii=False)}")
        print(f"  지수 대용 분봉 있는 날: {sum(1 for d in prep.days if prep.index_bars.get(d))}/{len(prep.days)}")
        print(f"  읽기 오류: {len(prep.errors)}  · {time.time() - t0:.0f}초")
        return 0
    sids = [s.strip().upper() for s in a.strategy.split(",") if s.strip()]
    fixed = None
    if a.fixed:
        fx = Path(a.fixed)
        fixed = json.loads(fx.read_text(encoding="utf-8") if fx.exists() else a.fixed)
    if a.fixed_from:
        fixed = fixed or {}
        for d in a.fixed_from.split(","):
            meta = json.loads((Path(d.strip()) / "summary.json").read_text(encoding="utf-8"))["meta"]
            fixed.update(meta["chosen"])
        print(f"[고정 조합] {fixed}")
    if len(sids) > 1 and not fixed:
        print("합산 실행은 각 전략의 확정 조합을 --fixed 로 주십시오(없으면 명세 기본값 사용).")
    out = a.out or (data / "backtest_minute")
    r = run(prep, sids, out, periods=Periods("", a.is_start, a.is_end, a.oos_start, a.oos_end), workers=workers,
            bench_runs=a.bench_runs, seed=a.seed, regime_override=a.regime_peak, fixed_params=fixed,
            trial_log=a.trial_log)
    print(f"[판정] D-063 기본: {r['judgments']['base']['overall']} · D_COMMON 보조: {r['judgments']['aux']['overall']}")
    print(f"[결과] {r['out'] / 'summary_1page.md'}")
    print(f"총 {time.time() - t0:.0f}초")
    return 0


if __name__ == "__main__":
    sys.exit(main())
