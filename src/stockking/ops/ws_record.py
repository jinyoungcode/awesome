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
from ..intraday.feed import MAX_SYMBOLS, Recorder, data_root, is_hourly_server_cut, measure_subscribe_limit

DISCONNECT_ALERT_COUNT = 3       # 총괄 12/3 기준(예시값) — 넘으면 DATA_STALE 경보 대상
DISCONNECT_ALERT_SEC = 60
# 12/3 분석: 7건 모두 매시 정각 서버 정리(재접속 ~1초). 이 유형은 매일 7회 생기므로 횟수 기준에서 빼고,
# 누적 시간(60초)에는 그대로 넣는다. 끊긴 정각 분은 REST 보충 대상(backfill_minutes).


def stale_alert(disconnect_at: list[str], down_seconds: float) -> bool:
    unexpected = [t for t in disconnect_at if not is_hourly_server_cut(t)]
    return len(unexpected) >= DISCONNECT_ALERT_COUNT or down_seconds > DISCONNECT_ALERT_SEC


def backfill_minutes(disconnect_at: list[str]) -> list[str]:
    """끊김이 걸친 분(HH:MM) — 장중 러너가 REST 당일 분봉으로 덮어쓸 대상."""
    from datetime import datetime, timedelta
    from ..intraday.feed import GAP_LEAD_MINUTES
    out = set()
    for t in disconnect_at:
        d = datetime.strptime(t[:5], "%H:%M")
        out |= {(d - timedelta(minutes=k)).strftime("%H:%M") for k in range(GAP_LEAD_MINUTES + 1)}
    return sorted(out)


def analyze_raw(path: Path) -> dict:
    """끊김 진단(읽기 전용): 각 끊김 시각, 직전 시세·PINGPONG 이후 경과, 재접속까지 공백, 시간대별 시세 메시지 수."""
    import gzip
    from datetime import datetime
    last_data = last_ping = down_at = None
    events, per_hour = [], {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            ts, k = datetime.fromisoformat(r["ts"]), r.get("kind")
            if k == "data":
                last_data = ts
                per_hour[ts.strftime("%H")] = per_hour.get(ts.strftime("%H"), 0) + 1
            elif k == "pingpong" or (k == "other" and "PINGPONG" in (r.get("msg") or "")):
                last_ping = ts
            elif k == "disconnect":
                down_at = ts
                events.append({"at": ts.strftime("%H:%M:%S"), "hourly": is_hourly_server_cut(ts.strftime("%H:%M:%S")),
                               "error": (r.get("error") or "")[:80],
                               "sec_since_data": round((ts - last_data).total_seconds(), 1) if last_data else None,
                               "sec_since_pingpong": round((ts - last_ping).total_seconds(), 1) if last_ping else None})
            elif k == "connect" and down_at is not None:
                events[-1]["reconnect_gap_sec"] = round((ts - down_at).total_seconds(), 1)
                down_at = None
    gaps = [e.get("reconnect_gap_sec") or 0 for e in events]
    at = [e["at"] for e in events]
    return {"file": str(path), "disconnect_count": len(events), "disconnect_total_sec": round(sum(gaps), 1),
            "hourly_server_cuts": sum(e["hourly"] for e in events),
            "data_stale_alert": stale_alert(at, sum(gaps)), "backfill_minutes": backfill_minutes(at),
            "disconnects": events, "data_msgs_per_hour": dict(sorted(per_hour.items()))}


def rebuild_from_raw(paths: list[Path], out_dir: Path | None) -> dict:
    """원문(raw) 재집계(읽기 전용 입력): 같은 파서·분봉 규칙으로 다시 만들고, 누적거래량으로 받지 못한 체결량을 센다.
    out_dir 를 주면 그 폴더에 종목별 csv.gz 를 쓴다(원래 minute_kr_rt 는 건드리지 않음)."""
    import gzip
    from datetime import datetime, timedelta
    from ..intraday.feed import GAP_LEAD_MINUTES, BarBuilder, parse_message, write_csv_gz
    day, bars, msgs, ticks, down_at = None, None, 0, 0, None
    for path in sorted(paths):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                ts, k = datetime.fromisoformat(r["ts"]), r.get("kind")
                if bars is None:
                    day = ts.strftime("%Y-%m-%d")
                    bars = BarBuilder(day)
                    bars.mark_incomplete(ts.strftime("%H%M%S"))     # 기록 시작 분은 부분 봉
                if k == "data":
                    kind, got = parse_message(r.get("msg") or "")
                    if kind == "data":
                        msgs += 1
                        ticks += len(got)
                        for t in got:
                            bars.add(t)
                elif k == "disconnect":
                    down_at = ts
                elif k == "connect" and down_at is not None:
                    # 12/4 실측: 끊기기 직전 분(09:28·09:31) 체결도 전송 중 유실 → 직전 분부터 표시
                    t = down_at.replace(second=0, microsecond=0) - timedelta(minutes=GAP_LEAD_MINUTES)
                    while t <= ts:
                        bars.mark_incomplete(t.strftime("%H%M%S"))
                        t += timedelta(minutes=1)
                    down_at = None
    if bars is None:
        return {"error": "원문에 기록 없음"}
    per_sym = {}
    for sym in sorted(bars.bars):
        rows = bars.rows(sym)
        if out_dir is not None:
            write_csv_gz(out_dir / f"date={day}" / f"{sym}.csv.gz", rows)
        miss = [r for r in rows if r["missed_volume"]]
        per_sym[sym] = {"bars": len(rows), "volume": sum(r["volume"] for r in rows),
                        "missed_volume": sum(r["missed_volume"] for r in rows),
                        "missed_minutes": [r["time"][:5] for r in miss][:20],
                        "first_tick": dict(zip(("time", "vol", "acc_vol"), bars.open_base.get(sym, ())))}
    return {"date": day, "files": [str(p) for p in sorted(paths)], "data_msgs": msgs, "ticks": ticks,
            "missed_volume_total": sum(v["missed_volume"] for v in per_sym.values()),
            "incomplete_minutes": sorted(m[:5] for m in bars.incomplete),
            "out_dir": str(out_dir / f"date={day}") if out_dir else None, "symbols": per_sym}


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
    g.add_argument("--analyze", metavar="RAW_JSONL_GZ", help="기록 원문 분석: 끊김 시각·직전 수신 간격·재접속 공백(접속 없음)")
    g.add_argument("--rebuild", nargs="+", metavar="RAW_JSONL_GZ",
                   help="원문 재집계: 분봉을 다시 만들어 minute_kr_rt_rebuild 에 쓰고 받지 못한 체결량(누적거래량 기준) 보고(접속 없음)")
    ap.add_argument("--until", default="1540", help="기록 종료 시각 HHMM (기본 15:40)")
    ap.add_argument("--measure-subscribe-limit", action="store_true", help="구독 상한 1→20→41→42 실측만 하고 종료")
    ap.add_argument("--data-root", help="기본 STOCKKING_DATA_ROOT 또는 %%USERPROFILE%%\\stockking-data")
    a = ap.parse_args(argv)
    if a.rebuild:
        root = Path(a.data_root) if a.data_root else data_root()
        out = rebuild_from_raw([Path(p) for p in a.rebuild], root / "clean" / "minute_kr_rt_rebuild")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if a.analyze:
        print(json.dumps(analyze_raw(Path(a.analyze)), ensure_ascii=False, indent=2))
        return 0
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
    from datetime import datetime as _dt
    if _dt.now().strftime("%H%M") >= a.until:
        print(f"이미 종료 시각({a.until[:2]}:{a.until[2:]})이 지났습니다 — 기록하지 않습니다(늦게 뜬 예약 실행 방지)")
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
    alert = stale_alert(st.disconnect_at, st.down_seconds)
    print(json.dumps({"ticks": st.ticks, "connects": st.connects, "disconnects": st.disconnects,
                      "hourly_server_cuts": st.hourly_disconnects,
                      "down_seconds": round(st.down_seconds, 1),
                      "data_stale_alert": alert,   # 정각 서버 정리 외 끊김 3회 이상 또는 누적 60초 초과
                      "backfill_minutes": backfill_minutes(st.disconnect_at),
                      "subscribe_ok": len(st.subscribe_ok), "subscribe_fail": st.subscribe_fail,
                      "bars_dir": str(root / "clean" / "minute_kr_rt" / f"date={rec.day}"),
                      "raw": str(rec.raw.path)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
