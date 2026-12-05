"""P1 분봉 백테스트 엔진 — 매매팀 테스트 벡터(D01 v0.4, tests/data/minute_bt) + 합성 데이터.

벡터 원본: teams/04-trading/research/testvectors (claude/stock-king-04-trading 5b4be62). 합성 값, 시장 데이터 아님.
"""

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

from stockking.backtest.minute.adapters import D01Adapter, D02Adapter
from stockking.backtest.minute.data import Pick, Prepared, prepare, read_day_file, select_interest, DaySummary
from stockking.backtest.minute.metrics import summarize
from stockking.backtest.minute.rules import DayCounters, IntradayLimits, IntradayRules
from stockking.backtest.minute.runner import neighbors, plateau_select, judge, overall
from stockking.backtest.minute.sim import COSTS_DCOMMON, SimConfig, simulate
from stockking.backtest.minute.synth import make_dataset

TV = Path(__file__).parent / "data" / "minute_bt"
EXP = json.loads((TV / "expected.json").read_text(encoding="utf-8"))


def bars_of(name):
    cont, _ = read_day_file(TV / name)
    return cont


def one_day_prep(name, sym, prev_close, market="K200", extra_bars=None):
    d = "2026-06-15"
    bars = bars_of(name) + (extra_bars or [])
    return Prepared("mem", "test", [d], {d: [Pick(sym, 5.0, 0.0, prev_close, market)]}, {d: {sym: bars}},
                    {d: {}}, {d: {}}, {sym: market}, 1)


CFG = SimConfig(r11=False, liq_frac=1e9)   # 벡터는 거래대금이 작아 유동성 상한을 끔


# ---------------------------------------------------------------- 벡터: 엔진 체결 가정
def test_vector_reader_parses_ts_format():
    b = bars_of("d01_case1.csv")
    assert b[0][0] == "09:00" and b[0][6] is None      # value 없음 → 종가×거래량 근사
    assert b[0][5] == 300000                            # v0.4 벡터: 09:00 시가 단일가 봉


def test_d01_v04_signal_fill_stop_target():
    e = EXP["d01_case1"]
    prep = one_day_prep("d01_case1.csv", "TEST01", e["prev_close"])
    res = simulate(prep, [D01Adapter()], prep.days, CFG)
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t["signal_t"] == e["signal_bar"] and t["entry_t"] == e["entry_bar"]
    assert t["entry_ref"] == e["backtest_fill_before_slippage"]
    assert t["entry_px"] == pytest.approx(e["backtest_fill_before_slippage"] * 1.0005)    # D-063 대형 0.05%
    assert t["stop0"] == pytest.approx(e["init_stop_on_raw_fill"])
    assert t["R"] == pytest.approx(e["R"])
    assert t["target"] == e["target_2R_tick_ceil"]


def test_d01_v04_average_excludes_0900_bar():
    e = EXP["d01_case1"]
    a = D01Adapter()
    from stockking.intraday.strategies import DayState, MBar
    st, obj = DayState("T", e["prev_close"]), a.new_day("T", e["prev_close"])
    sigs = []
    for b in bars_of("d01_case1.csv"):
        st.add(MBar(*b))
        s = a.on_bar(obj, st)
        if s:
            sigs.append(s)
    assert obj.or_avg_value == pytest.approx(e["or_avg_1min_value"])
    assert [s.bar for s in sigs] == ["09:32"]
    assert sigs[0].vwap == pytest.approx(e["breakout_checks"][1]["vwap"], abs=0.01)


def test_d01_aux_slippage_matches_vector():
    e = EXP["d01_case1"]
    prep = one_day_prep("d01_case1.csv", "TEST01", e["prev_close"])
    t = simulate(prep, [D01Adapter()], prep.days, replace(CFG, costs=COSTS_DCOMMON)).trades[0]
    assert t["entry_px"] == pytest.approx(e["backtest_fill_after_slippage_KOSPI_0.10pct"])


def test_d01_case2_narrow_range_no_trade():
    prep = one_day_prep("d01_case2.csv", "TEST02", 20000)
    assert simulate(prep, [D01Adapter()], prep.days, CFG).trades == []


def test_d02_limit_fill_one_tick_through_and_stop():
    e = EXP["d02_case1"]
    prep = one_day_prep("d02_case1.csv", "TEST03", e["prev_close"])
    res = simulate(prep, [D02Adapter()], prep.days, CFG)
    t = res.trades[0]
    assert t["signal_t"] == e["first_signal"]["bar"]
    assert t["entry_t"] == "10:40" and t["entry_ref"] == e["entry_limit"] and t["entry_px"] == e["entry_limit"]
    assert t["stop0"] == pytest.approx(e["init_stop"], abs=0.01)


def test_market_entry_cancelled_when_next_open_above_cap():
    e = EXP["d01_case1"]
    bars = [list(b) for b in bars_of("d01_case1.csv")]
    i = [b[0] for b in bars].index("09:33")
    bars[i][1] = int(10350 * 1.006)          # 다음 봉 시가 > 신호 종가 × 1.005
    bars[i][2] = max(bars[i][2], bars[i][1])
    d = "2026-06-15"
    prep = Prepared("mem", "t", [d], {d: [Pick("T", 5, 0, e["prev_close"], "K200")]},
                    {d: {"T": [tuple(b) for b in bars]}}, {d: {}}, {d: {}}, {}, 1)
    res = simulate(prep, [D01Adapter()], prep.days, CFG)
    assert res.trades == [] and res.rejects.get("CANCEL_CAP_EXCEEDED") == 1


def test_delay_stress_fills_one_bar_later():
    e = EXP["d01_case1"]
    prep = one_day_prep("d01_case1.csv", "TEST01", e["prev_close"])
    res = simulate(prep, [D01Adapter()], prep.days, replace(CFG, delay_min=1))
    assert all(t["entry_t"] == "09:34" for t in res.trades)


# ---------------------------------------------------------------- 손절·익절·시간 청산
def _flat_day(sym="S", start=10000, n=380):
    out = []
    for k in range(n):
        m = 9 * 60 + k
        if m >= 15 * 60 + 20:
            break
        out.append((f"{m // 60:02d}:{m % 60:02d}", start, start + 10, start - 10, start, 1000, None))
    return out


def test_stop_first_when_stop_and_target_same_bar():
    e = EXP["d01_case1"]
    extra = []
    bars = bars_of("d01_case1.csv")
    last = bars[-1][0]
    m = int(last[:2]) * 60 + int(last[3:]) + 1
    while m < 9 * 60 + 50:
        extra.append((f"{m // 60:02d}:{m % 60:02d}", 10400, 10410, 10390, 10400, 1000, None))
        m += 1
    extra.append((f"{m // 60:02d}:{m % 60:02d}", 10400, 11000, 10000, 10400, 1000, None))   # 손절·익절 동시
    prep = one_day_prep("d01_case1.csv", "TEST01", e["prev_close"], extra_bars=extra)
    t = simulate(prep, [D01Adapter()], prep.days, CFG).trades[0]
    assert t["reason"] == "X_STOP"


def test_time_exit_at_1510_open_and_costs():
    e = EXP["d01_case1"]
    bars = bars_of("d01_case1.csv")
    m = 9 * 60 + 41
    extra = []
    while m < 15 * 60 + 20:
        extra.append((f"{m // 60:02d}:{m % 60:02d}", 10400, 10410, 10395, 10400, 1000, None))
        m += 1
    prep = one_day_prep("d01_case1.csv", "TEST01", e["prev_close"], extra_bars=extra)
    t = simulate(prep, [D01Adapter()], prep.days, CFG).trades[0]
    assert t["reason"] == "X_TIME" and t["exit_t"] == "15:10" and t["exit_ref"] == 10400
    ev = t["entry_ref"] * t["qty"]
    # 왕복 비용 = 수수료 0.15%×2 + 매도세 0.20% + 슬리피지 0.05%×2 (KOSPI200) ≈ 0.60%
    assert (t["commission"] + t["tax"] + t["slippage"]) / ev == pytest.approx(0.0060, abs=0.0002)
    assert t["net_pnl"] == pytest.approx(t["gross_pnl"] - t["commission"] - t["tax"] - t["slippage"], abs=0.05)
    _ = bars


# ---------------------------------------------------------------- 관문
def test_intraday_rules_limits():
    r = IntradayRules()
    c = DayCounters()
    kw = dict(strategy="D02", symbol="A", signal_t="10:00", order_t="10:01", open_total=0, open_strategy=0,
              strategy_max_per_stock=2)
    assert r.check_entry(c, **kw) is None
    c.record_entry("D02", "A")
    c.record_entry("D02", "A")
    assert r.check_entry(c, **kw) == "SYMBOL_ROUNDTRIPS"
    c.undo_entry("D02", "A")
    assert r.check_entry(c, **kw) is None
    assert r.check_entry(c, **{**kw, "order_t": "09:14", "signal_t": "09:13"}) == "TIME_WINDOW"
    assert r.check_entry(c, **{**kw, "signal_t": "14:31"}) == "TIME_WINDOW"
    assert r.check_entry(c, **{**kw, "open_total": 3}) == "MAX_CONCURRENT"
    assert r.check_entry(c, **{**kw, "open_strategy": 2}) == "STRATEGY_CONCURRENT"
    assert r.check_entry(c, **{**kw, "open_total": 1}, max_concurrent_override=1) == "MAX_CONCURRENT"
    c2 = DayCounters()
    for s in "BCDE":
        c2.record_entry("D01", s)
    assert r.check_entry(c2, **{**kw, "strategy": "D01", "symbol": "Z"}) == "STRATEGY_DAILY_ENTRIES"
    c2.halted = True
    assert r.check_entry(c2, **kw) == "DAY_HALT"
    assert r.exit_allowed("X_TP", 9) is False and r.exit_allowed("X_TP", 10) is True
    assert r.exit_allowed("X_STOP", 0) is True


def test_sizing_slot_risk_liquidity_one_share():
    r = IntradayRules()
    q, _ = r.size(equity=10_000_000, slots=5, price=10_000, risk_per_share=200, risk_cap=0.02, liquidity_value=None, liq_frac=0.05)
    assert q == 220                                    # 슬롯 200만 × 110%
    q, note = r.size(equity=10_000_000, slots=5, price=10_000, risk_per_share=200, risk_cap=0.0025, liquidity_value=None, liq_frac=0.05)
    assert q == 125 and note == "RISK_CAP_REDUCED"
    q, note = r.size(equity=10_000_000, slots=5, price=10_000, risk_per_share=200, risk_cap=0.02, liquidity_value=10_000_000, liq_frac=0.05)
    assert q == 50 and note == "LIQUIDITY_REDUCED"
    q, note = r.size(equity=150_000, slots=5, price=40_000, risk_per_share=800, risk_cap=0.02, liquidity_value=None, liq_frac=0.05)
    assert q == 1 and note == "ONE_SHARE_OVER"
    q, note = r.size(equity=150_000, slots=5, price=60_000, risk_per_share=800, risk_cap=0.02, liquidity_value=None, liq_frac=0.05)
    assert q == 0 and note == "ONE_SHARE_TOO_BIG"


# ---------------------------------------------------------------- 일중 한도·+5% 규칙
def _crash_prep(drop_to, sym="C"):
    """09:16 돌파로 D01 진입시키고, 이후 가격을 drop_to 까지 떨어뜨리는 하루."""
    bars = []
    for k in range(15):
        bars.append((f"09:{k:02d}", 10000, 10100, 9900, 10000, 1000, None))
    bars.append(("09:15", 10050, 10200, 10050, 10200, 5000, None))   # 돌파
    p = 10200
    for k in range(16, 300):
        m = 9 * 60 + k
        q = p if k < 20 else drop_to
        bars.append((f"{m // 60:02d}:{m % 60:02d}", q, q + 5, q - 5, q, 1000, None))
    d = "2026-06-15"
    return Prepared("mem", "t", [d], {d: [Pick(sym, 5, 0, 10000, "K200")]}, {d: {sym: bars}}, {d: {}}, {d: {}}, {}, 1)


def test_day_limit_halts_and_liquidates():
    prep = _crash_prep(9000)
    # 슬롯 1개(100%)·위험 상한 해제로 −10% 갭 하락 → 손실 한도 발동 확인
    cfg = replace(CFG, slots=1, limits=IntradayLimits(risk_per_trade=1.0), target_rules=False)
    res = simulate(prep, [D01Adapter({"stop_pct": 0.03})], prep.days, cfg)
    d = res.daily[0]
    assert d["touch3"] and d["trough"] <= -0.05
    assert res.trades[0]["reason"] in ("X_STOP", "X_KILL")


def test_plus5_reach_raises_stop_and_records_time():
    prep = _crash_prep(11200)                          # +10% 상승
    cfg = replace(CFG, slots=1, limits=IntradayLimits(risk_per_trade=1.0))
    res = simulate(prep, [D01Adapter({"stop_pct": 0.03})], prep.days, cfg)
    d = res.daily[0]
    assert d["reach_t"] and d["peak"] >= 0.05
    assert res.trades[0]["reason"] in ("X_TP", "X_TIME", "X_STOP")


# ---------------------------------------------------------------- 선정·고원·판정
def test_interest_selection_gap_rvol_top15_and_v4():
    days = [f"2026-01-{i:02d}" for i in range(1, 23)]
    summ = {}
    for i, d in enumerate(days):
        today = {}
        for k in range(40):
            s = f"{100000 + 10 * k:06d}"
            last = i == len(days) - 1
            v15 = 1e9 * (5 if (last and k < 20) else 1)
            today[s] = DaySummary(10_000 if not (last and k == 0) else 11_000, 10_000, 1e10 + k * 1e8, v15, 380)
        today["100005"] = DaySummary(10_000, 10_000, 1e11, 1e10 if i == len(days) - 1 else 1e9, 380)  # 우선주
        summ[d] = today
    picks, excl, elig, v4 = select_interest(days, summ, {})
    last = picks[days[-1]]
    assert len(last) == 15 and all(p.rvol >= 2 for p in last)
    assert "100000" not in {p.symbol for p in last}            # 갭 +10% 제외
    assert "100005" not in {p.symbol for p in last}            # 우선주 제외
    assert excl.get("GAP_OUT_OF_RANGE") == 1
    # V4: 전일 거래대금 상위 38 안에서만 (k=0,1 은 하위라 빠짐)
    assert {p.symbol for p in v4[days[-1]]} <= {f"{100000 + 10 * k:06d}" for k in range(2, 40)}


def test_plateau_picks_neighbor_mean_not_peak():
    grid = {"a": [1, 2, 3], "b": [1, 2, 3]}
    vals = {(1, 1): 0.05, (2, 2): 0.01, (2, 1): 0.0, (1, 2): 0.0}
    rows = [{"params": {"a": a, "b": b}, "stats": {"trades": 10, "avg_net_ret": vals.get((a, b), 0.008)}}
            for a in grid["a"] for b in grid["b"]]
    best, _ = plateau_select(grid, rows)
    assert best["params"] != {"a": 1, "b": 1}
    assert len(neighbors(grid, {"a": 2, "b": 2})) == 4


def test_judge_discard_on_negative_oos():
    st = {"is": {"trades": 200}, "oos": {"trades": 60, "avg_net_ret": -0.001, "sharpe": 1.2},
          "full": {"cost_multiple": 2.5, "mdd": -0.05, "touch3_per_year": 1, "net_ex_top5": 1},
          "delay": {"net_pnl": 1}, "slip2": {"pf": 1.3}, "bench": {"top_pct_sharpe": 0.01},
          "up": {"avg_net_ret": 0.01}, "down": {"avg_net_ret": 0.01}}
    rows = judge(st)
    assert overall(rows) == "폐기" and rows[0]["verdict"] == "폐기"
    st["oos"]["avg_net_ret"] = 0.002
    assert overall(judge(st)) == "채택"


# ---------------------------------------------------------------- 합성 데이터 전체 경로
@pytest.fixture(scope="module")
def synth_prep(tmp_path_factory):
    root = tmp_path_factory.mktemp("syn")
    make_dataset(root, n_symbols=24, n_days=45, seed=3)
    return prepare(root, workers=1, log=lambda *a: None)


def test_loader_excludes_auction_and_values_from_cum(synth_prep):
    d = synth_prep.days[-1]
    for s, bl in synth_prep.bars[d].items():
        assert all(b[0] < "15:20" for b in bl)
        assert bl[0][6] is not None and bl[0][6] > 0


def test_simulation_deterministic_and_gate_invariants(synth_prep):
    days = synth_prep.days[22:]
    cfg = SimConfig()
    r1 = simulate(synth_prep, [D01Adapter(), D02Adapter()], days, cfg)
    r2 = simulate(synth_prep, [D01Adapter(), D02Adapter()], days, cfg)
    assert r1.trades == r2.trades
    by_day = {}
    for t in r1.trades:
        by_day.setdefault(t["date"], []).append(t)
        if t["reason"] == "X_TP":
            assert t["hold_min"] >= 10
    for d, ts in by_day.items():
        assert len(ts) <= 8
        assert sum(1 for t in ts if t["strategy"] == "D01") <= 4
        syms = {}
        for t in ts:
            syms[t["symbol"]] = syms.get(t["symbol"], 0) + 1
        assert max(syms.values()) <= 2
        # 동시 보유 ≤ 3
        ev = sorted([(t["entry_t"], 1) for t in ts] + [(t["exit_t"], -1) for t in ts], key=lambda x: (x[0], x[1]))
        cur = mx = 0
        for _, k in ev:
            cur += k
            mx = max(mx, cur)
        assert mx <= 3
    s = summarize(r1.trades, r1.daily, cfg.capital)
    assert s["days"] == len(days)


def test_cli_run_writes_reports(synth_prep, tmp_path):
    from stockking.backtest.minute.runner import Periods, run
    days = synth_prep.days
    per = Periods("", days[22], days[35], days[36], days[-1])
    r = run(synth_prep, ["D01"], tmp_path, periods=per, workers=1, bench_runs=20, log=lambda *a: None)
    out = r["out"]
    for f in ("report.md", "summary_1page.md", "summary.json", "trades_full_base.csv", "grid_is.csv"):
        assert (out / f).exists()
    with (tmp_path / "trial_log.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert sum(1 for x in rows if x["phase"] == "IS_GRID") == 27
    assert sum(1 for x in rows if x["phase"] == "OOS_ONCE") == 3
    txt = (out / "summary_1page.md").read_text(encoding="utf-8")
    assert "생존편향" in txt and "판정" in txt
