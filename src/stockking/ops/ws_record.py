"""장중 실시간 시세 기록(P0 '기록만', D-054·D-057) — 주문 없음, 계좌 잠금 안 잡음, 모의 웹소켓만.

    .\\.venv\\Scripts\\python.exe -m stockking.ops.ws_record --measure-subscribe-limit --symbols-file 감시종목.txt
    .\\.venv\\Scripts\\python.exe -m stockking.ops.ws_record --symbols-file 감시종목.txt --until 1540

- 감시 종목은 최대 40개(구독 상한 실측 전), 체결가(H0STCNT0)만 구독.
- 결과: <data_root>/clean/minute_kr_rt/date=…/<종목>.csv.gz, raw/kis_ws_kr/…, reports/…  (data_root = STOCKKING_DATA_ROOT 또는 %USERPROFILE%\\stockking-data)
- 장 마감 뒤 자료팀: collect.py minute (REST 적재) → collect.py minute-reconcile --date 오늘
- 사전 설치: .\\.venv\\Scripts\\python.exe -m pip install --require-hashes -r requirements-intraday.txt
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .. import config
from ..broker.kis import KisPaperClient, KisPaperCredentials
from ..intraday import ws as wsmod
from ..intraday.feed import MAX_SYMBOLS, Recorder, data_root, measure_subscribe_limit


def _symbols(a) -> list[str]:
    raw = a.symbols.split(",") if a.symbols else Path(a.symbols_file).read_text(encoding="utf-8-sig").split()
    out = []
    for s in raw:
        s = s.strip().split(",")[0].zfill(6) if s.strip() else ""
        if s and s.isdigit() and s not in out:
            out.append(s)
    if not out:
        raise ValueError("감시 종목이 없습니다 (--symbols 또는 --symbols-file)")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols", help="005930,000660,…")
    g.add_argument("--symbols-file", help="한 줄에 종목코드 하나(첫 칸)")
    ap.add_argument("--until", default="1540", help="기록 종료 시각 HHMM (기본 15:40)")
    ap.add_argument("--measure-subscribe-limit", action="store_true", help="구독 상한 1→20→41→42 실측만 하고 종료")
    ap.add_argument("--data-root", help="기본 STOCKKING_DATA_ROOT 또는 %%USERPROFILE%%\\stockking-data")
    a = ap.parse_args(argv)
    if config.resolve_mode() is not config.TradingMode.PAPER:
        raise PermissionError("시세 기록은 모의(PAPER) 모드에서만 실행합니다")
    syms = _symbols(a)
    root = Path(a.data_root) if a.data_root else data_root()
    # 주문 클라이언트가 아니라 접속키 발급에만 쓴다 — make_client(계좌 잠금)를 거치지 않음
    key = KisPaperClient(KisPaperCredentials.from_env()).approval_key()
    if a.measure_subscribe_limit:
        out = measure_subscribe_limit(key, syms, wsmod.connect, root=root)
        for st in out["steps"]:
            print(f"  {st['n']}종목: " + (st.get("skipped") or
                  f"구독 성공 {st['ok']} · 실패 {len(st['fail'])} · 시세 수신 {st['data_symbols']}종목"
                  + (f" · 오류 {st['error']}" if st.get("error") else "")
                  + (f" · 실패 예 {next(iter(st['fail'].values()))}" if st["fail"] else "")))
        print(f"→ {out['path']}")
        return 0
    if len(syms) > MAX_SYMBOLS:
        print(f"감시 종목 {len(syms)}개 중 앞 {MAX_SYMBOLS}개만 기록합니다(구독 상한 실측 전 제한)")
        syms = syms[:MAX_SYMBOLS]
    print(f"시세 기록 시작: {len(syms)}종목, {a.until[:2]}:{a.until[2:]} 까지 (Ctrl+C 로 중지해도 기록은 저장됨)")
    rec = Recorder(key, syms, wsmod.connect, root=root)
    try:
        st = rec.run(until_hhmm=a.until)
    except KeyboardInterrupt:
        st = rec.stats
        print("\n사용자 중지 — 지금까지 기록 저장 완료")
    print(json.dumps({"ticks": st.ticks, "connects": st.connects, "disconnects": st.disconnects,
                      "subscribe_ok": len(st.subscribe_ok), "subscribe_fail": st.subscribe_fail,
                      "bars_dir": str(root / "clean" / "minute_kr_rt" / f"date={rec.day}"),
                      "raw": str(rec.raw.path)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
