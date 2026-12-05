"""전략 어댑터 — 신호 계산은 `stockking.intraday.strategies`(장중 러너와 공유하는 순수 함수)를 그대로 쓴다.

여기에는 **신호 규칙을 새로 만들지 않는다.** (임시: D01 v0.4 E4 평균 보정 — D01Adapter.on_bar 설명 참고) 엔진이 부르는 공통 모양(새 날 상태, 봉마다 판정, 진입 방식,
손절·목표, 순위, 파라미터 그리드)으로 감싸기만 한다. 예외 1건:
- D02 보유 중 추세 이탈 청산(명세 §6 '종가 < VWAP × (1 − break_band) → 다음 1분 시장가')은 strategies.py 에
  아직 함수가 없어 `hold_exit` 에 한 줄로 둔다(러너팀이 strategies.py 에 넣으면 그 함수로 교체).
"""

from __future__ import annotations

from dataclasses import replace
from itertools import product

from ...intraday.strategies import D01Day, D01Params, D02Day, D02Params, DayState, Signal


class Adapter:
    sid = ""
    entry_type = "market"         # market: 다음 봉 시가 + 슬리피지 / limit: 지정가 1틱 관통
    max_per_stock = 1
    be_mult = 1.007
    be_trigger_r = 1.0
    limit_valid_min = 5
    market_cap_mult = 1.005       # 시장성 진입 상한 = 신호 봉 종가 × 1.005
    grid: dict[str, list] = {}
    default: dict = {}

    def __init__(self, params: dict | None = None) -> None:
        self.params = {**self.default, **(params or {})}

    @classmethod
    def combos(cls) -> list[dict]:
        keys = list(cls.grid)
        return [dict(zip(keys, v)) for v in product(*(cls.grid[k] for k in keys))]

    def label(self) -> str:
        return ",".join(f"{k}={self.params[k]}" for k in self.grid)

    # --- 봉 처리
    def new_day(self, symbol: str, prev_close: int):
        raise NotImplementedError

    def on_bar(self, obj, st: DayState) -> Signal | None:
        return obj.on_bar(st)

    def reject(self, obj, sig: Signal) -> None:
        """관문·용량 사유로 진입하지 못한 신호 — 다음 봉에서 다시 판정할 수 있게 둔다."""

    def filled(self, obj) -> None:
        """진입 체결 후 상태 갱신(종목당 횟수 등)."""

    def entry_limit(self, obj, sig: Signal) -> int:
        raise NotImplementedError

    def stop(self, obj, entry: float, sig: Signal) -> float:
        raise NotImplementedError

    def target(self, obj, entry: float, sig: Signal) -> float:
        raise NotImplementedError

    def hold_exit(self, obj, st: DayState) -> str | None:
        return None

    def rank(self, sig: Signal, rvol: float) -> tuple:
        return (-rvol, sig.symbol)


class D01Adapter(Adapter):
    sid = "D01"
    entry_type = "market"
    max_per_stock = 1
    be_mult = 1.007
    grid = {"or_minutes": [5, 15, 30], "stop_pct": [0.015, 0.02, 0.03], "vol_mult": [1.0, 1.5, 2.0]}
    default = {"or_minutes": 15, "stop_pct": 0.02, "vol_mult": 1.5}

    v04_shim_used = False

    def __init__(self, params=None):
        super().__init__(params)
        self.p = replace(D01Params(), **self.params)
        self.be_mult = self.p.be_mult
        self.be_trigger_r = self.p.be_trigger_r

    def new_day(self, symbol, prev_close):
        return D01Day(self.p)

    def on_bar(self, obj, st):
        """D01 v0.4(매매팀 12/4): E4 평균 = 09:01 ~ OR 끝 봉 평균(09:00 봉 제외). OR 고가·저가는 09:00 포함 그대로.
        [임시 어댑터] strategies.py 가 아직 v0.3(09:00 포함)이면, OR 이 정해지는 봉에서 평균을 v0.4 로 바꾸고
        그 봉 판정을 다시 한다. strategies.py 가 v0.4 로 고쳐지면 값이 같아 아무 일도 하지 않는다."""
        first = obj.or_high is None and not obj.excluded
        sig = obj.on_bar(st)
        if first and obj.or_high is not None and not obj.excluded:
            end = obj._or_end()
            orb = [x for x in st.bars if "09:01" <= x.t < end]
            v04 = sum(x.val for x in orb) / len(orb) if orb else obj.or_avg_value
            if abs(v04 - obj.or_avg_value) > 1e-6 * max(1.0, v04):
                self.v04_shim_used = True
                obj.or_avg_value = v04
                obj.fired = False
                sig = obj.on_bar(st)
        return sig

    def reject(self, obj, sig):
        obj.fired = False          # E7(한도) 때문에 못 들어간 경우: 이후 봉에서 E3~E6 재판정 허용

    def stop(self, obj, entry, sig):
        return obj.stop_for(entry)

    def target(self, obj, entry, sig):
        return obj.target_for(entry)


class D02Adapter(Adapter):
    sid = "D02"
    entry_type = "limit"
    max_per_stock = 2
    grid = {"up_threshold": [0.02, 0.03, 0.04], "stop_buffer": [0.007, 0.010, 0.015], "tp_mode": ["1.5R", "2R", "HOD"]}
    default = {"up_threshold": 0.03, "stop_buffer": 0.010, "tp_mode": "HOD"}

    def __init__(self, params=None):
        super().__init__(params)
        self.p = replace(D02Params(), **self.params)
        self.be_mult = self.p.be_mult
        self.max_per_stock = self.p.max_per_stock

    def new_day(self, symbol, prev_close):
        return D02Day(self.p)

    def filled(self, obj):
        obj.entries += 1

    def entry_limit(self, obj, sig):
        return obj.entry_limit(sig)

    def stop(self, obj, entry, sig):
        return obj.stop_for(entry, sig)

    def target(self, obj, entry, sig):
        return obj.target_for(entry, sig)

    def hold_exit(self, obj, st):
        if st.bars[-1].close < st.vwaps[-1] * (1 - self.p.break_band):
            return "X_BREAK"       # 명세 §6 '추세 이탈 X_STOP' — 다음 봉 시가 시장가
        return None

    def rank(self, sig, rvol):
        return (sig.close / sig.vwap - 1, -rvol, sig.symbol)


ADAPTERS = {"D01": D01Adapter, "D02": D02Adapter}


def get_adapter(sid: str) -> type[Adapter]:
    if sid not in ADAPTERS:
        raise SystemExit(f"{sid}: 신호 함수가 아직 stockking.intraday.strategies 에 없습니다"
                         f" (지원: {', '.join(ADAPTERS)}). D03 은 러너팀 신호 함수가 들어오면 연결합니다.")
    return ADAPTERS[sid]
