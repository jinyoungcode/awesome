"""장중 러너 MVP 실행 명령 — 모의 계좌 데이트레이딩 (D-064, paper 전용). 시세 기록(ws_record)을 겸한다.

    .\\.venv\\Scripts\\python.exe -m stockking.ops.intraday_paper prep --date 2026-12-07     # 후보 38 + ETF 2 (전날 저녁·당일 아침)
    .\\.venv\\Scripts\\python.exe -m stockking.ops.intraday_paper run                         # 08:50 ~ 15:40
    .\\.venv\\Scripts\\python.exe -m stockking.ops.intraday_paper status                      # 전략 사용 여부·오늘 요약

- 후보: clean/minute_kr(REST 분봉) 최근 20거래일로 계산. 원주가 ≥ 2,000원, 20일 평균 거래대금 ≥ 50억, 전일 거래대금 상위 38종목
  + 지수 대용 ETF 069500·229200(R11). RVOL15 기준값 = 20일 평균 09:00~09:14 누적 거래대금.
- 전략 사용 여부(D-066): var\\…\\intraday\\strategies_enabled.json  {"D01": true, "D02": false}. 백테스트 판정으로 켜고 끔.
- 결과: 감사 로그(journal), var\\…\\intraday\\state_<날짜>.json(재시작용), summary_<날짜>.json(관심 목록 수·슬리피지 등),
  경보 <data>\\ops_log\\ALERT_<날짜>_intraday.txt. 분봉·원문은 ws_record 와 같은 곳(clean\\minute_kr_rt, raw\\kis_ws_kr).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from datetime import date, datetime
from pathlib import Path

from .. import config
from ..paths import var_root

N_CANDIDATES = 38
MIN_PRICE = 2_000
MIN_AVG_VALUE = 5_000_000_000
LOOKBACK = 20
DEFAULT_ENABLED = {"D01": True, "D02": False}


def intraday_dir() -> Path:
    return var_root() / "intraday"


def enabled_path() -> Path:
    return intraday_dir() / "strategies_enabled.json"


def load_enabled() -> frozenset:
    p = enabled_path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({**DEFAULT_ENABLED, "_note": "D-066: 백테스트 판정으로 켜고 끔. 12/7 D01 시험 운용"},
                                ensure_ascii=False, indent=2), encoding="utf-8")
    d = json.loads(p.read_text(encoding="utf-8"))
    return frozenset(k for k, v in d.items() if not k.startswith("_") and v is True)


def _day_stats(f: Path) -> dict | None:
    """REST 분봉 하루: 전체 거래대금, 09:14 까지 누적 거래대금, 마지막 가격."""
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    rows = [r for r in rows if r.get("time", "") <= "15:30:59" and r.get("cum_value")]
    if not rows:
        return None
    early = [r for r in rows if r["time"] <= "09:14:59"]
    return {"value": int(rows[-1]["cum_value"]), "v15": int(early[-1]["cum_value"]) if early else 0,
            "close": int(rows[-1]["close"])}


def build_candidates(data_root: Path, day: date, markets: dict[str, str] | None = None) -> dict:
    base = data_root / "clean" / "minute_kr"
    days = sorted(d for d in base.glob("date=*") if d.name.split("=", 1)[1] < day.isoformat())[-LOOKBACK:]
    if len(days) < 5:
        raise RuntimeError(f"REST 분봉이 {len(days)}일뿐입니다({base}) — 후보를 만들 수 없음")
    stats: dict[str, list[dict]] = {}
    for d in days:
        for f in d.glob("*.csv.gz"):
            s = _day_stats(f)
            if s:
                stats.setdefault(f.name[:6], []).append({**s, "date": d.name[5:]})
    last_day = days[-1].name[5:]
    rows = []
    for sym, ss in stats.items():
        if sym in ("069500", "229200") or ss[-1]["date"] != last_day:
            continue
        avg = sum(x["value"] for x in ss) / len(ss)
        base15 = sum(x["v15"] for x in ss) / len(ss)
        if ss[-1]["close"] < MIN_PRICE or avg < MIN_AVG_VALUE or base15 <= 0:
            continue
        rows.append((ss[-1]["value"], sym, ss[-1]["close"], avg, base15))
    rows.sort(key=lambda r: (-r[0], r[1]))
    markets = markets or {}
    out = {s: {"prev_close": c, "market": markets.get(s, ""), "avg20_value": round(a), "rvol_base": round(b15),
               "prev_value": v} for v, s, c, a, b15 in rows[:N_CANDIDATES]}
    for m, e in (("KOSPI", "069500"), ("KOSDAQ", "229200")):
        ss = stats.get(e)
        out[e] = {"prev_close": ss[-1]["close"] if ss else None, "market": "ETF", "proxy_for": m}
    return {"date": day.isoformat(), "based_on": [d.name[5:] for d in days], "eligible": len(rows),
            "rule": "D-064 (b): 20일 평균 거래대금 ≥ 50억·원주가 ≥ 2,000원 중 전일 거래대금 상위 38 + ETF 2",
            "warning": "종목 상태(관리·경고 등) 이력 미반영, 351종목 안에서만 선정", "symbols": out}


def _markets(data_root: Path) -> dict[str, str]:
    ins = sorted((data_root / "s02_inputs").glob("20*"))
    for d in reversed(ins):
        f = d / "markets.csv"
        if f.exists():
            with f.open(encoding="utf-8-sig") as fh:
                return {r["symbol"].zfill(6): r["market"] for r in csv.DictReader(fh)}
    return {}


def candidates_path(day: date) -> Path:
    return intraday_dir() / f"candidates_{day:%Y%m%d}.json"


def prep(day: date, data_root: Path) -> dict:
    c = build_candidates(data_root, day, _markets(data_root))
    p = candidates_path(day)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return c


def _alert_fn(day: date):
    from .scheduler import _notify, ops_log_dir

    def alert(msg: str) -> None:
        f = ops_log_dir() / f"ALERT_{day:%Y%m%d}_intraday.txt"
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%H:%M:%S} {msg}\n")
        _notify(f"[주식왕 모의 단타] {msg}")
    return alert


def run(until: str, data_root: Path) -> int:
    from ..broker.kis import KisPaperClient, KisPaperCredentials
    from ..intraday import ws as wsmod
    from ..intraday.feed import KST, Recorder
    from ..intraday.paper_runner import PaperRunner
    from ..risk.stages import operating_capital
    from .common import journal_path
    from ..audit import Journal

    if config.resolve_mode() is not config.TradingMode.PAPER or config.account_profile() == "live":
        raise PermissionError("장중 러너 MVP 는 모의(PAPER) 전용입니다(D-064)")
    now = datetime.now(KST)
    if now.strftime("%H%M") >= until:
        print(f"이미 종료 시각({until})이 지났습니다 — 실행하지 않습니다")
        return 0
    day = now.date()
    cp = candidates_path(day)
    cand = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else prep(day, data_root)
    enabled = load_enabled()
    syms = list(cand["symbols"])
    print(f"장중 러너(모의): 후보 {len(syms)}종목(ETF 포함), 전략 {sorted(enabled) or '없음(기록만)'}, {until[:2]}:{until[2:]} 까지")
    kis = KisPaperClient(KisPaperCredentials.from_env())
    key = kis.approval_key()
    rec = Recorder(key, syms, wsmod.connect, root=data_root)
    runner = PaperRunner(kis, Journal(journal_path(day)), cand, operating_capital(), lambda: datetime.now(KST),
                         intraday_dir() / f"state_{day:%Y%m%d}.json", alert=_alert_fn(day), enabled=enabled)
    bars = rec.bars
    runner.bar_source = lambda s, m: bars.bars.get(s, {}).get(m)
    runner.incomplete_source = lambda s, m: (m in bars.incomplete or (s, m) in bars.incomplete_sym
                                             or getattr(bars.bars.get(s, {}).get(m), "missed_volume", 0) > 0)
    runner.rest_minutes = lambda sym: kis.inquire_minute_today(sym, "091500")    # RT3 OR 구간 보정
    rec.on_tick, rec.on_loop = runner.on_tick, runner.on_loop
    try:
        st = rec.run(until_hhmm=until)
    except KeyboardInterrupt:
        st = rec.stats
        print("\n사용자 중지 — 보유가 남아 있으면 직접 확인하세요(재실행하면 청산만 합니다)")
    if rec.hook_errors:
        runner.halt(f"러너 처리 오류 {rec.hook_errors}회(기록은 계속됨)")
    summ = {"date": day.isoformat(), **runner.summary(), "ticks": st.ticks, "disconnects": st.disconnects,
            "subscribe_fail": st.subscribe_fail, "raw": str(rec.raw.path)}
    (intraday_dir() / f"summary_{day:%Y%m%d}.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1),
                                                                encoding="utf-8")
    print(json.dumps({k: v for k, v in summ.items() if k != "slippage_vs_signal"}, ensure_ascii=False, indent=1))
    return 1 if runner.positions else 0


class _ReplayBroker:
    """재생용 가짜 모의 브로커: 지정가에 바로 전량 체결(낙관적). 주문은 증권사로 나가지 않는다."""
    is_paper = True

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.last_response = {"output": {"KRX_FWDG_ORD_ORGNO": "REPLAY"}}

    def place_order(self, o):
        from ..broker.base import BrokerOrderResult
        odno = f"{len(self.orders) + 1:010d}"
        self.orders[odno] = {"o": o, "canceled": False}
        return BrokerOrderResult(True, o.client_order_id, odno, "재생 체결")

    def cancel_order(self, odno, sym, qty, krx_org_no=None):
        from ..broker.base import BrokerOrderResult
        self.orders[odno]["canceled"] = True
        return BrokerOrderResult(True, "", odno, "재생 취소")

    def inquire_daily_orders(self, ymd):
        return [{"odno": k, "filled_qty": v["o"].quantity, "avg_price": float(v["o"].limit_price),
                 "ord_qty": v["o"].quantity, "canceled": v["canceled"]} for k, v in self.orders.items()]


def replay(raws: list[Path], day: date, data_root: Path, enabled: frozenset, out_dir: Path) -> dict:
    """기록 원문(raw/kis_ws_kr)을 시간 순서대로 러너에 다시 흘려 '그날 러너가 무엇을 했을지' 본다(주문 없음).
    후보는 그날 기준으로 다시 만든다. 체결은 지정가 즉시 전량(낙관적) — 신호·관문·청산 흐름 점검용."""
    from ..audit import Journal
    from ..intraday.feed import BarBuilder, parse_message
    from ..intraday.paper_runner import PaperRunner
    from ..risk.stages import operating_capital
    cand = build_candidates(data_root, day, _markets(data_root))
    out_dir.mkdir(parents=True, exist_ok=True)
    clock = {"t": None}
    for f in (out_dir / "replay_state.json", out_dir / "replay_journal.jsonl"):
        f.unlink(missing_ok=True)
    runner = PaperRunner(_ReplayBroker(), Journal(out_dir / "replay_journal.jsonl"), cand, operating_capital(),
                         lambda: clock["t"], out_dir / "replay_state.json", enabled=enabled, log=lambda *_: None)
    bars = BarBuilder(day.isoformat())
    runner.bar_source = lambda s, m: bars.bars.get(s, {}).get(m)
    runner.incomplete_source = lambda s, m: (m in bars.incomplete or (s, m) in bars.incomplete_sym
                                             or getattr(bars.bars.get(s, {}).get(m), "missed_volume", 0) > 0)
    syms = set(cand["symbols"])

    def rest_file(sym: str) -> list[dict]:       # 재생에서는 그날 저장된 REST 분봉(clean/minute_kr)으로 보정
        f = data_root / "clean" / "minute_kr" / f"date={day.isoformat()}" / f"{sym}.csv.gz"
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            return [{"time": r["time"][:5], **{k: int(r[k]) for k in ("open", "high", "low", "close", "volume")},
                     "cum_value": int(r["cum_value"]) if r.get("cum_value") else None} for r in csv.DictReader(fh)]
    runner.rest_minutes = rest_file
    n = 0
    for path in sorted(raws):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                clock["t"] = datetime.fromisoformat(r["ts"])
                if r.get("kind") == "data":
                    kind, ticks = parse_message(r.get("msg") or "")
                    for t in ticks if kind == "data" else []:
                        if t.symbol in syms:
                            bars.add(t)
                            runner.on_tick(t)
                            n += 1
                runner.on_loop()
    return {"day": day.isoformat(), "ticks_used": n, "candidates_in_raw": len({s for s in bars.bars} & syms),
            **runner.summary(), "journal": str(out_dir / "replay_journal.jsonl")}


def main(argv: list[str] | None = None) -> int:
    from ..intraday.feed import data_root
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--date", type=date.fromisoformat, default=date.today())
    r = sub.add_parser("run")
    r.add_argument("--until", default="1540")
    sub.add_parser("status")
    rp = sub.add_parser("replay", help="기록 원문으로 러너 재생(주문 없음, 지정가 즉시 체결 가정)")
    rp.add_argument("raw", nargs="+")
    rp.add_argument("--date", type=date.fromisoformat, required=True)
    rp.add_argument("--strategies", default="D01")
    rp.add_argument("--data-root")
    for x in (p, r):
        x.add_argument("--data-root")
    a = ap.parse_args(argv)
    root = Path(getattr(a, "data_root", None) or data_root())
    if a.cmd == "prep":
        c = prep(a.date, root)
        print(f"{a.date} 후보 {len(c['symbols'])}종목(ETF 2 포함), 조건 통과 {c['eligible']}종목, 기준일 {c['based_on'][-1]}")
        print(f"→ {candidates_path(a.date)}")
        return 0
    if a.cmd == "replay":
        out = replay([Path(x) for x in a.raw], a.date, root, frozenset(x for x in a.strategies.split(",") if x),
                     intraday_dir() / f"replay_{a.date:%Y%m%d}")
        print(json.dumps({k: v for k, v in out.items() if k != "slippage_vs_signal"}, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "status":
        print(f"전략 사용 여부: {sorted(load_enabled())} ({enabled_path()})")
        s = intraday_dir() / f"summary_{date.today():%Y%m%d}.json"
        print(s.read_text(encoding="utf-8") if s.exists() else "오늘 요약 없음")
        return 0
    return run(a.until, root)


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
