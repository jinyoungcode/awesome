"""국내 데이트레이딩 신호(D01 ORB, D02 VWAP 눌림) — 장중 러너와 분봉 백테스트가 함께 쓰는 순수 계산 (D-063·D-064).

규칙 근거: teams/04-trading/strategies/D_COMMON.md, D01_ORB_KR.md(v0.4),  D02_VWAP_PULLBACK_KR.md
검증: 매매팀 테스트 벡터(tests/data/testvectors, tests/test_intraday_strategies.py)

- 봉 시각은 봉 **시작** 시각(HH:MM). 신호는 봉이 닫힌 뒤 판정, 체결은 다음 봉.
- 거래대금 = 봉 value(누적 차분)가 있으면 그 값, 없으면 종가 × 거래량(매매팀 README 규칙).
- VWAP = 09:00 부터 Σ(전형가 × 거래량) ÷ Σ거래량, 전형가 = (고+저+종)/3.
- 주문·수량·관문은 여기서 하지 않는다(신호와 손절·목표 가격까지만).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..krx import tick_size


@dataclass(frozen=True)
class MBar:
    t: str                      # "HH:MM" 봉 시작
    open: int
    high: int
    low: int
    close: int
    volume: int
    value: float | None = None  # 1분 거래대금(누적 차분). 없으면 종가×거래량
    incomplete: bool = False    # 실시간 봉 누락 표시(RT2: 진입 판정에 쓰지 않음)

    @property
    def val(self) -> float:
        return self.value if self.value is not None else self.close * self.volume


class DayState:
    """한 종목 하루치 봉과 누적 지표(VWAP, HOD)."""

    def __init__(self, symbol: str, prev_close: int | None = None) -> None:
        self.symbol = symbol
        self.prev_close = prev_close
        self.bars: list[MBar] = []
        self.vwaps: list[float] = []
        self._pv = 0.0
        self._v = 0
        self.hod: list[int] = []

    def add(self, b: MBar) -> None:
        if self.bars and b.t <= self.bars[-1].t:
            raise ValueError(f"{self.symbol} 봉 순서 오류: {self.bars[-1].t} 다음 {b.t}")
        self._pv += (b.high + b.low + b.close) / 3 * b.volume
        self._v += b.volume
        self.bars.append(b)
        self.vwaps.append(self._pv / self._v if self._v else float(b.close))
        self.hod.append(max(b.high, self.hod[-1]) if self.hod else b.high)

    def idx(self, t: str) -> int | None:
        for i in range(len(self.bars) - 1, -1, -1):
            if self.bars[i].t == t:
                return i
        return None


def ceil_tick(p: float) -> int:
    t = tick_size(int(p))
    return int(math.ceil(p / t) * t)


def floor_tick(p: float) -> int:
    t = tick_size(int(p))
    return int(math.floor(p / t) * t)


def _hm_add(t: str, minutes: int) -> str:
    h, m = int(t[:2]), int(t[3:5]) + minutes
    return f"{h + m // 60:02d}:{m % 60:02d}"


# ---------------------------------------------------------------- D01 ORB
@dataclass(frozen=True)
class D01Params:
    or_minutes: int = 15
    stop_pct: float = 0.02
    vol_mult: float = 1.5
    min_or_range: float = 0.01
    max_or_range: float = 0.06
    entry_deadline: str = "11:00"
    tp_r: float = 2.0
    be_trigger_r: float = 1.0
    be_mult: float = 1.007


@dataclass
class Signal:
    strategy: str
    symbol: str
    bar: str                    # 신호 봉(닫힌 봉) 시각
    close: int
    vwap: float
    info: dict = field(default_factory=dict)


@dataclass
class D01Day:
    """종목 하루 D01 판정 상태. on_bar 를 봉마다 부르면 처음 E2~E5 를 모두 만족한 봉에서 Signal 을 한 번 낸다."""
    p: D01Params = field(default_factory=D01Params)
    or_high: int | None = None
    or_low: int | None = None
    or_avg_value: float | None = None
    excluded: str | None = None         # 그날 제외 사유
    fired: bool = False

    def _or_end(self) -> str:
        return _hm_add("09:00", self.p.or_minutes)

    def on_bar(self, st: DayState) -> Signal | None:
        b = st.bars[-1]
        if self.excluded or self.fired:
            return None
        end = self._or_end()
        if b.t < end:
            return None
        if self.or_high is None:
            orb = [x for x in st.bars if "09:00" <= x.t < end]
            # D01 §11.1 ①·RT3: OR 구간 봉이 빠졌거나 incomplete 면 그날 제외
            if len(orb) < self.p.or_minutes or any(x.incomplete for x in orb):
                self.excluded = "OR_INCOMPLETE"
                return None
            self.or_high, self.or_low = max(x.high for x in orb), min(x.low for x in orb)
            # D01 v0.4(매매팀 12/6): E4 평균은 09:00 시가 단일가 봉을 뺀 09:01~OR 끝 봉 평균. OR 고저·RVOL15 는 09:00 포함
            avg_bars = [x for x in orb if x.t > "09:00"]
            self.or_avg_value = sum(x.val for x in avg_bars) / len(avg_bars)
            rng = self.or_high / self.or_low - 1
            if rng < self.p.min_or_range or rng > self.p.max_or_range:
                self.excluded = f"OR_RANGE {rng:.3%}"
                return None
        if b.t > self.p.entry_deadline or b.incomplete:
            return None
        vw = st.vwaps[-1]
        if b.close > self.or_high and b.val >= self.p.vol_mult * self.or_avg_value and b.close > vw:
            self.fired = True
            return Signal("D01", st.symbol, b.t, b.close, vw,
                          {"or_high": self.or_high, "or_low": self.or_low, "or_avg_value": self.or_avg_value,
                           "value": b.val})
        return None

    def stop_for(self, entry: float) -> float:
        return max(self.or_low, entry * (1 - self.p.stop_pct))

    def target_for(self, entry: float) -> int:
        return ceil_tick(entry + self.p.tp_r * (entry - self.stop_for(entry)))


# ---------------------------------------------------------------- D02 VWAP 눌림
@dataclass(frozen=True)
class D02Params:
    up_threshold: float = 0.03
    stop_buffer: float = 0.010
    tp_mode: str = "HOD"                # 1.5R | 2R | HOD
    above_vwap_min: int = 30
    touch_band: float = 0.003
    break_band: float = 0.005
    max_stop_pct: float = 0.025
    window_start: str = "10:00"
    window_end: str = "14:30"
    max_per_stock: int = 2
    be_mult: float = 1.006


@dataclass
class D02Day:
    p: D02Params = field(default_factory=D02Params)
    excluded: str | None = None
    entries: int = 0

    def on_bar(self, st: DayState) -> Signal | None:
        k = len(st.bars) - 1
        b = st.bars[k]
        if self.excluded or self.entries >= self.p.max_per_stock or st.prev_close is None:
            return None
        if b.t < self.p.window_start or b.t > self.p.window_end or b.incomplete:
            return None
        if k < self.p.above_vwap_min:
            return None
        vw = st.vwaps
        last3 = range(k - 3, k)
        # break_band: 종가 < VWAP×(1−0.5%) 면 추세 이탈 → 그 종목 오늘 제외 (판정 창 안에서)
        if b.close < vw[k] * (1 - self.p.break_band):
            self.excluded = "VWAP_BREAK"
            return None
        e2 = b.close >= st.prev_close * (1 + self.p.up_threshold)
        e3 = all(st.bars[i].close > vw[i] for i in range(k - self.p.above_vwap_min, k - 3))
        e4 = any(st.bars[i].low <= vw[i] * (1 + self.p.touch_band) for i in last3)
        e5 = all(st.bars[i].close >= vw[i] * (1 - self.p.break_band) for i in last3)
        e6 = b.close > st.bars[k - 1].high
        if any(st.bars[i].incomplete for i in range(k - self.p.above_vwap_min, k)):
            return None
        if e2 and e3 and e4 and e5 and e6:
            return Signal("D02", st.symbol, b.t, b.close, vw[k],
                          {"prev_high": st.bars[k - 1].high, "hod": st.hod[k]})
        return None

    def entry_limit(self, sig: Signal) -> int:
        return floor_tick(sig.close)

    def stop_for(self, entry: float, sig: Signal) -> float:
        return max(sig.vwap * (1 - self.p.stop_buffer), entry * (1 - self.p.max_stop_pct))

    def target_for(self, entry: float, sig: Signal) -> int:
        r = entry - self.stop_for(entry, sig)
        if self.p.tp_mode == "1.5R":
            return ceil_tick(entry + 1.5 * r)
        if self.p.tp_mode == "2R":
            return ceil_tick(entry + 2 * r)
        hod = sig.info["hod"] - tick_size(int(sig.info["hod"]))
        return max(int(hod), ceil_tick(entry + r))


def limit_filled(limit: int, bar: MBar) -> bool:
    """D_COMMON §4 GD9: 이후 봉 저가가 지정가보다 1틱 이상 낮을 때만 체결."""
    return bar.low <= limit - tick_size(limit)
