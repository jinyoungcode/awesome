"""매매팀 테스트 벡터(teams/04-trading/research/testvectors, 12/2) — D01·D02 신호 계산이 기대값과 같아야 한다."""
import csv
import json
from pathlib import Path

import pytest

from stockking.intraday.strategies import D01Day, D02Day, DayState, MBar, ceil_tick, limit_filled

TV = Path(__file__).parent / "data" / "testvectors"
EXP = json.loads((TV / "expected.json").read_text(encoding="utf-8"))


def load(name):
    with (TV / name).open(encoding="utf-8") as fh:
        return [MBar(r["ts"][11:16], int(r["open"]), int(r["high"]), int(r["low"]), int(r["close"]), int(r["volume"]))
                for r in csv.DictReader(fh)]


def run(bars, day, prev_close=None):
    st = DayState("T", prev_close)
    sigs = []
    for b in bars:
        st.add(b)
        s = day.on_bar(st)
        if s:
            sigs.append(s)
    return st, sigs


def test_d01_case1_breakout_after_value_filter():
    e = EXP["d01_case1"]
    bars = load("d01_case1.csv")
    d = D01Day()
    st, sigs = run(bars, d)
    assert (d.or_high, d.or_low) == (e["or_high"], e["or_low"])
    assert d.or_avg_value == pytest.approx(e["or_avg_1min_value"])
    assert d.or_avg_value != pytest.approx(e["or_avg_1min_value_if_0900_included_WRONG"])   # v0.4: 09:00 봉 제외
    assert [s.bar for s in sigs] == [e["signal_bar"]]
    assert sigs[0].vwap == pytest.approx(e["breakout_checks"][1]["vwap"], abs=0.01)
    i = st.idx(e["signal_bar"])
    fill = st.bars[i + 1].open
    assert st.bars[i + 1].t == e["entry_bar"] and fill == e["backtest_fill_before_slippage"]
    assert fill * 1.001 == pytest.approx(e["backtest_fill_after_slippage_KOSPI_0.10pct"])
    assert d.stop_for(fill) == pytest.approx(e["init_stop_on_raw_fill"])
    assert fill - d.stop_for(fill) == pytest.approx(e["R"])
    assert d.target_for(fill) == e["target_2R_tick_ceil"]


def test_d01_case2_narrow_range_excluded():
    d = D01Day()
    _, sigs = run(load("d01_case2.csv"), d)
    assert sigs == [] and d.excluded.startswith("OR_RANGE")


def test_d01_incomplete_or_bar_skips_day():
    bars = load("d01_case1.csv")
    bars[3] = MBar(**{**bars[3].__dict__, "incomplete": True})
    d = D01Day()
    _, sigs = run(bars, d)
    assert sigs == [] and d.excluded == "OR_INCOMPLETE"


def test_d02_case1_pullback_signal_limit_fill_and_stop():
    e = EXP["d02_case1"]
    bars = load("d02_case1.csv")
    d = D02Day()
    st, sigs = run(bars, d, prev_close=e["prev_close"])
    assert sigs[0].bar == e["first_signal"]["bar"] and sigs[0].close == e["first_signal"]["close"]
    assert sigs[0].vwap == pytest.approx(e["first_signal"]["vwap"], abs=0.01)
    lim = d.entry_limit(sigs[0])
    assert lim == e["entry_limit"]
    nxt = st.bars[st.idx(sigs[0].bar) + 1]
    assert limit_filled(lim, nxt) is e["filled_on_1040"]
    assert d.stop_for(lim, sigs[0]) == pytest.approx(e["init_stop"], abs=0.01)


def test_incomplete_signal_bar_never_fires():
    bars = load("d01_case1.csv")
    i = [b.t for b in bars].index("09:32")
    bars[i] = MBar(**{**bars[i].__dict__, "incomplete": True})
    _, sigs = run(bars, D01Day())
    assert all(s.bar != "09:32" for s in sigs)


def test_ceil_tick():
    assert ceil_tick(10774.4) == 10780 and ceil_tick(20561.2) == 20600
