"""장중 러너 MVP(D-064) — 가짜 브로커·가짜 시계로 하루 흐름: 관심 종목 → D01 신호 → 진입 → 체결 → 목표/손절/시간 청산,
fail-closed(예외·재시작·시세 끊김), 슬리피지 기록, 전략 사용 여부(D-066)."""
import csv
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from stockking.audit import Journal
from stockking.broker.base import BrokerOrderResult
from stockking.intraday import feed
from stockking.intraday.paper_runner import PaperRunner

KST = timezone(timedelta(hours=9))
TV = Path(__file__).parent / "data" / "testvectors"
DAY = datetime(2026, 12, 7, tzinfo=KST)


class FakeKis:
    is_paper = True

    def __init__(self):
        self.orders, self.fill_now, self.cancels = {}, True, []
        self.last_response = {"output": {"KRX_FWDG_ORD_ORGNO": "00950"}}
        self.n = 0
        self.fail_inquiry = False

    def place_order(self, o):
        self.n += 1
        odno = f"{self.n:010d}"
        self.orders[odno] = {"o": o, "filled": o.quantity if self.fill_now else 0, "canceled": False}
        return BrokerOrderResult(True, o.client_order_id, odno, "주문 완료")

    def cancel_order(self, odno, sym, qty, krx_org_no=None):
        self.cancels.append(odno)
        self.orders[odno]["canceled"] = True
        return BrokerOrderResult(True, "", odno, "취소 완료")

    def inquire_daily_orders(self, ymd):
        if self.fail_inquiry:
            raise RuntimeError("EGW00201")
        return [{"odno": k, "filled_qty": v["filled"], "avg_price": float(v["o"].limit_price) if v["filled"] else 0.0,
                 "ord_qty": v["o"].quantity, "canceled": v["canceled"]} for k, v in self.orders.items()]


def vector_bars():
    rows = list(csv.DictReader((TV / "d01_case1.csv").open(encoding="utf-8")))
    out, cum = {}, 0
    for r in rows:
        c, v = int(r["close"]), int(r["volume"])
        cum += c * v
        out[r["ts"][11:16] + ":00"] = feed.Bar(int(r["open"]), int(r["high"]), int(r["low"]), c, v, cum)
    return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKKING_OPERATING_CAPITAL", "10000000")
    monkeypatch.setenv("STOCKKING_KILL_SWITCH_FILE", str(tmp_path / "KILL"))
    clock = {"t": DAY.replace(hour=9, minute=0)}
    bars = vector_bars()
    kis = FakeKis()
    alerts = []
    cand = {"symbols": {"012345": {"prev_close": 10000, "market": "KOSPI", "rvol_base": 1e9},
                        "069500": {"prev_close": 30000, "market": "ETF"},
                        "229200": {"prev_close": 8000, "market": "ETF"}}}

    def make(enabled=frozenset({"D01"})):
        r = PaperRunner(kis, Journal(tmp_path / "j.jsonl"), cand, 10_000_000, lambda: clock["t"],
                        tmp_path / "state.json", alert=alerts.append, enabled=enabled, log=lambda *_: None)
        r.bar_source = lambda s, m: bars.get(m) if s == "012345" else None
        return r
    return {"clock": clock, "kis": kis, "alerts": alerts, "make": make, "bars": bars, "tmp": tmp_path}


def tick(sym, price, day_open=None):
    return feed.Tick(sym, "000000", price, 1, None, None, day_open)


def run_until(r, env, hhmm, price_at=None):
    """09:00 부터 hhmm 까지 1분마다: 체결가 틱 → 다음 분 :02 에 on_loop."""
    c = env["clock"]
    while c["t"].strftime("%H:%M") < hhmm:
        m = c["t"].strftime("%H:%M") + ":00"
        b = env["bars"].get(m)
        px = price_at(m) if price_at else (b.close if b else None)
        if px:
            r.on_tick(tick("012345", px, 10100))
        c["t"] = (c["t"] + timedelta(minutes=1)).replace(second=2)
        r.on_tick(tick("069500", 30000, 30000))              # 시세 살아 있음(R9)
        r.on_loop()


def events(env, name):
    import json
    return [json.loads(x) for x in (env["tmp"] / "j.jsonl").read_text(encoding="utf-8").splitlines()
            if json.loads(x)["event"] == name]


def test_d01_entry_fill_and_slippage_recorded(env):
    r = env["make"]()
    run_until(r, env, "09:34")
    assert r.watch == ["012345"]
    sent = events(env, "intraday_entry_sent")
    assert len(sent) == 1 and sent[0]["symbol"] == "012345" and sent[0]["limit"] == 10360   # 현재가 10,350 + 1틱
    assert sent[0]["qty"] == 193                                     # 목표 2,000,000원 ÷ 10,360
    fill = events(env, "intraday_fill")[0]
    assert fill["signal_close"] == 10350 and fill["slip_vs_signal"] == pytest.approx(10360 / 10350 - 1, abs=1e-5)
    p = r.positions["012345"]
    assert p.stop == pytest.approx(10152.8) and p.target == 10780
    s = r.summary()
    assert s["watch_n"] == 1 and s["slippage_vs_signal"]["n"] == 1


def test_take_profit_only_after_min_hold_and_stop(env):
    r = env["make"]()
    run_until(r, env, "09:34")
    env["clock"]["t"] = env["clock"]["t"].replace(minute=38)
    r.on_tick(tick("012345", 10800))                       # 목표 위지만 진입 10분 전 → 익절 안 함
    assert not events(env, "intraday_exit_sent")
    env["clock"]["t"] = env["clock"]["t"].replace(minute=45)
    r.on_tick(tick("012345", 10800))
    ex = events(env, "intraday_exit_sent")
    assert ex[0]["reason"] == "X_TP" and ex[0]["limit"] == 10780
    env["clock"]["t"] = env["clock"]["t"] + timedelta(seconds=5)
    r.on_loop()
    assert "012345" not in r.positions and r.realized > 0


def test_stop_loss_sells_marketable(env):
    r = env["make"]()
    run_until(r, env, "09:34")
    r.on_tick(tick("012345", 10100))
    ex = events(env, "intraday_exit_sent")
    assert ex[0]["reason"] == "X_STOP" and ex[0]["limit"] == 9900      # 10,100 × 0.98 호가 올림


def test_time_exit_1510_and_eod_1515(env):
    r = env["make"]()
    run_until(r, env, "09:34")
    env["kis"].fill_now = False                              # 청산이 안 팔리는 상황
    env["clock"]["t"] = DAY.replace(hour=15, minute=10, second=3)
    r.on_loop()
    assert events(env, "intraday_exit_sent")[0]["reason"] == "X_TIME"
    env["clock"]["t"] = DAY.replace(hour=15, minute=15, second=3)
    r.on_loop()
    assert env["kis"].cancels and any(e["reason"] == "X_EOD" for e in events(env, "intraday_exit_sent"))
    assert any("15:15" in a for a in env["alerts"])


def test_unfilled_entry_cancelled_after_30s(env):
    env["kis"].fill_now = False
    r = env["make"]()
    run_until(r, env, "09:34")
    env["clock"]["t"] = env["clock"]["t"] + timedelta(seconds=40)
    r.on_loop()
    assert env["kis"].cancels and not r.positions


def test_exception_halts_new_entries_but_recording_continues(env):
    r = env["make"]()
    r.bar_source = lambda s, m: (_ for _ in ()).throw(RuntimeError("boom"))
    run_until(r, env, "09:40")
    assert r.halted and "boom" in r.halted and not events(env, "intraday_entry_sent")


def test_restart_same_day_exits_only(env):
    r = env["make"]()
    run_until(r, env, "09:34")
    r2 = env["make"]()
    assert r2.halted.startswith("RESTART") and "012345" in r2.positions


def test_disabled_strategy_produces_no_signal(env):
    r = env["make"](enabled=frozenset())
    run_until(r, env, "09:40")
    assert not events(env, "intraday_signal")


def test_market_drop_blocks_entry(env):
    r = env["make"]()
    c = env["clock"]
    while c["t"].strftime("%H:%M") < "09:34":
        b = env["bars"].get(c["t"].strftime("%H:%M") + ":00")
        if b:
            r.on_tick(tick("012345", b.close, 10100))
        c["t"] = (c["t"] + timedelta(minutes=1)).replace(second=2)
        r.on_tick(tick("069500", 29500, 30000))                # −1.67%
        r.on_loop()
    assert any(e["reason"] == "R11_MARKET_DROP" for e in events(env, "intraday_skip"))


def test_inquiry_failures_halt(env):
    env["kis"].fill_now = False                              # 진입 주문이 걸려 있는 상태에서 조회 실패
    r = env["make"]()
    run_until(r, env, "09:34")
    env["kis"].fail_inquiry = True
    for i in range(6):
        env["clock"]["t"] += timedelta(seconds=4)
        r.on_loop()
    assert r.halted and "체결 조회" in r.halted


def test_live_broker_refused(env):
    env["kis"].is_paper = False
    with pytest.raises(PermissionError):
        env["make"]()


def test_prep_candidates_from_rest_minutes(tmp_path):
    import gzip as gz
    from stockking.ops import intraday_paper as ip
    base = tmp_path / "clean" / "minute_kr"
    for i, d in enumerate(["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]):
        for sym, px, val in (("005930", 70000, 9e11), ("000660", 150000, 5e11), ("111111", 1500, 9e11),
                             ("222222", 5000, 1e9), ("069500", 30000, 1e11), ("229200", 8000, 5e10)):
            f = base / f"date={d}" / f"{sym}.csv.gz"
            f.parent.mkdir(parents=True, exist_ok=True)
            with gz.open(f, "wt", encoding="utf-8") as fh:
                fh.write("date,symbol,time,open,high,low,close,volume,cum_value\n")
                fh.write(f"{d},{sym},09:14:00,{px},{px},{px},{px},1,{int(val * 0.1)}\n")
                fh.write(f"{d},{sym},15:30:00,{px},{px},{px},{px},1,{int(val)}\n")
    c = ip.build_candidates(tmp_path, date(2026, 12, 7), {"005930": "KOSPI"})
    s = c["symbols"]
    assert list(s)[:2] == ["005930", "000660"]                     # 전일 거래대금 순
    assert "111111" not in s and "222222" not in s                 # 원주가 2,000 미만·거래대금 50억 미만 제외
    assert s["005930"]["rvol_base"] == int(9e10) and s["005930"]["market"] == "KOSPI"
    assert s["069500"]["proxy_for"] == "KOSPI" and s["229200"]["proxy_for"] == "KOSDAQ"


def test_strategies_enabled_file_default_d01(tmp_path, monkeypatch):
    from stockking.ops import intraday_paper as ip
    monkeypatch.setattr(ip, "intraday_dir", lambda: tmp_path)
    assert ip.load_enabled() == frozenset({"D01"})
    import json
    (tmp_path / "strategies_enabled.json").write_text(json.dumps({"D01": False, "D02": True}), encoding="utf-8")
    assert ip.load_enabled() == frozenset({"D02"})


def test_replay_runs_raw_through_runner(tmp_path, monkeypatch):
    """12/4 원문으로 주말에 러너를 재생해 볼 수 있어야 한다(주문 없음)."""
    import gzip as gz
    import json
    from stockking.ops import intraday_paper as ip
    monkeypatch.setenv("STOCKKING_OPERATING_CAPITAL", "10000000")
    monkeypatch.setenv("STOCKKING_KILL_SWITCH_FILE", str(tmp_path / "KILL"))
    monkeypatch.setattr(ip, "build_candidates", lambda root, day, m=None: {"symbols": {
        "012345": {"prev_close": 10000, "market": "KOSPI", "rvol_base": 1e8}, "069500": {"prev_close": 30000}}})
    raw = tmp_path / "raw.jsonl.gz"
    rows = list(csv.DictReader((TV / "d01_case1.csv").open(encoding="utf-8")))
    acc_v = acc_val = 0
    with gz.open(raw, "wt", encoding="utf-8") as fh:
        for r in rows:
            hh = r["ts"][11:16].replace(":", "")
            for sec, px in (("05", r["open"]), ("20", r["high"]), ("40", r["low"]), ("58", r["close"])):
                v = int(r["volume"]) // 4
                acc_v += v
                acc_val += int(px) * v
                f = ["0"] * 46
                f[0], f[1], f[2], f[7], f[12], f[13], f[14] = "012345", hh + sec, px, "10100", str(v), str(acc_v), str(acc_val)
                fh.write(json.dumps({"ts": f"2026-12-04T{hh[:2]}:{hh[2:]}:{sec}+09:00", "kind": "data",
                                     "msg": "0|H0STCNT0|001|" + "^".join(f)}) + "\n")
    out = ip.replay([raw], date(2026, 12, 4), tmp_path, frozenset({"D01"}), tmp_path / "rp")
    assert out["watch"] == ["012345"] and out["entries"]["D01"] == 1


def test_zero_entry_reasons_are_logged(env):
    """대표PC 12/6: 진입 0건이면 관심 종목별 D01 판정(제외 사유·신호 없음)이 남아야 한다."""
    bars = env["bars"]
    cum = 0
    for k in sorted(bars):                                   # 09:15 이후 거래대금을 줄여 신호 없게(누적도 다시 계산)
        b = bars[k]
        v = b.volume if k < "09:15:00" else 1
        cum += b.close * v
        bars[k] = feed.Bar(b.open, b.high, b.low, b.close, v, cum)
    r = env["make"]()
    run_until(r, env, "11:02")
    st = events(env, "intraday_d01_status")
    assert st and st[0]["status"] == "NO_SIGNAL" and st[0]["closes_above_or"] >= 1
    wl = events(env, "intraday_watchlist")[0]
    assert wl["screened"][0]["symbol"] == "012345" and "no_data" in wl


def test_or_bars_incomplete_are_corrected_from_rest(env):
    """대표PC 12/6 재생: 실시간 09:00 봉이 늘 incomplete(장전 누적·체결 누락)라 D01 이 매일 OR_INCOMPLETE 로 제외됨
    → RT3: 09:15 에 REST 당일 분봉으로 OR 구간을 바꿔 판정."""
    r = env["make"]()
    r.incomplete_source = lambda s, m: m == "09:00:00"
    rest = [{"time": k[:5], "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume,
             "cum_value": b.cum_value} for k, b in sorted(env["bars"].items()) if k < "09:15:00"]
    r.rest_minutes = lambda sym: rest
    run_until(r, env, "09:34")
    assert events(env, "intraday_or_correction")[0]["ok"] is True
    assert len(events(env, "intraday_entry_sent")) == 1


def test_or_incomplete_without_rest_skips_day(env):
    r = env["make"]()
    r.incomplete_source = lambda s, m: m == "09:00:00"
    run_until(r, env, "09:34")
    assert not events(env, "intraday_entry_sent")
    st = events(env, "intraday_d01_status")
    assert st and st[0]["reason"] == "OR_INCOMPLETE"
