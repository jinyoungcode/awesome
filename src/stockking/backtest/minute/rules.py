"""장중 관문 규칙 `IntradayRules` (INTRADAY_DAYTRADING_DESIGN §2, D_COMMON §1, DAYTRADING_BACKTEST_JUDGMENT ③) — 순수 계산.

백테스트와 장중 러너가 같은 판정을 쓰도록 상태를 밖에서 넘겨받는 함수로만 만든다(주문·파일 접근 없음).
러너 쪽 관문(risk/)으로 옮길 때 이 클래스를 그대로 import 하면 된다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

PROTECTIVE_EXITS = frozenset({"X_STOP", "X_KILL", "X_EOD", "X_ADMIN", "X_PROTECT", "X_BREAK"})


@dataclass(frozen=True)
class IntradayLimits:
    min_hold_min: int = 10            # R2: 익절·전략 청산은 진입 10분 뒤부터 (손절·보호 청산은 언제나)
    symbol_roundtrips: int = 2        # R1: 같은 종목 하루 왕복 2회
    day_roundtrips: int = 20          # 설계 §2: 하루 총 왕복 20회 (관문 상한)
    dt_daily_entries: int = 8         # R6: 데이트레이딩 전체 하루 8건
    strategy_daily_entries: int = 4   # R6: 전략별 4건
    max_concurrent: int = 3           # R5: 데이트레이딩 동시 3종목
    strategy_concurrent: int = 2      # 판정표 ③ 3.2: 전략별 동시 2종목
    entry_start: str = "09:15"        # R4 (주문 시각)
    entry_end: str = "14:30"          # R4 (신호 봉 시각 상한)
    no_new_after: str = "15:10"       # R3
    day_limit: float = 0.05           # R7 D-028 일중 한도(모의·T0 −5%)
    internal_stop: float = 0.02       # R7 매매팀 내부: 데이트레이딩 손익 −2% 에서 신규 진입 중단
    risk_per_trade: float = 0.02      # R8: 1건 손실 ≤ 총자산 2%
    max_one_share_weight: float = 0.30  # D-025: 1주 예외는 1주 가격 ≤ 총자산 30%


@dataclass
class DayCounters:
    entries_by_symbol: dict = field(default_factory=dict)      # 종목 → 진입 횟수(전략 무관)
    entries_by_strategy_symbol: dict = field(default_factory=dict)
    entries_by_strategy: dict = field(default_factory=dict)
    entries: int = 0
    halted: bool = False             # D-028 일중 한도 → 그날 종료
    soft_stop: bool = False          # 내부 −2% → 신규 중단

    def record_entry(self, strategy: str, symbol: str) -> None:
        self.entries += 1
        self.entries_by_symbol[symbol] = self.entries_by_symbol.get(symbol, 0) + 1
        k = (strategy, symbol)
        self.entries_by_strategy_symbol[k] = self.entries_by_strategy_symbol.get(k, 0) + 1
        self.entries_by_strategy[strategy] = self.entries_by_strategy.get(strategy, 0) + 1

    def undo_entry(self, strategy: str, symbol: str) -> None:
        """진입 주문이 체결되지 않고 취소됨 → 횟수에서 뺀다(하루 건수는 체결된 진입만 센다)."""
        self.entries -= 1
        self.entries_by_symbol[symbol] -= 1
        self.entries_by_strategy_symbol[(strategy, symbol)] -= 1
        self.entries_by_strategy[strategy] -= 1


class IntradayRules:
    def __init__(self, limits: IntradayLimits | None = None) -> None:
        self.lim = limits or IntradayLimits()

    def check_entry(self, c: DayCounters, *, strategy: str, symbol: str, signal_t: str, order_t: str,
                    open_total: int, open_strategy: int, strategy_max_per_stock: int,
                    max_concurrent_override: int | None = None) -> str | None:
        """신규 진입 가능하면 None, 아니면 사유 코드. open_* 는 보유 + 미체결 진입 주문 수."""
        L = self.lim
        if c.halted:
            return "DAY_HALT"
        if c.soft_stop:
            return "DT_SOFT_STOP"
        if order_t < L.entry_start or signal_t > L.entry_end or order_t >= L.no_new_after:
            return "TIME_WINDOW"
        if c.entries >= L.day_roundtrips:
            return "DAY_ROUNDTRIPS"
        if c.entries >= L.dt_daily_entries:
            return "DT_DAILY_ENTRIES"
        if c.entries_by_strategy.get(strategy, 0) >= L.strategy_daily_entries:
            return "STRATEGY_DAILY_ENTRIES"
        if c.entries_by_symbol.get(symbol, 0) >= L.symbol_roundtrips:
            return "SYMBOL_ROUNDTRIPS"
        if c.entries_by_strategy_symbol.get((strategy, symbol), 0) >= strategy_max_per_stock:
            return "STRATEGY_PER_STOCK"
        cap = L.max_concurrent if max_concurrent_override is None else min(L.max_concurrent, max_concurrent_override)
        if open_total >= cap:
            return "MAX_CONCURRENT"
        if open_strategy >= L.strategy_concurrent:
            return "STRATEGY_CONCURRENT"
        return None

    def exit_allowed(self, reason: str, held_min: int) -> bool:
        """R2 MIN_HOLD: 보호 청산은 언제나, 그 밖(X_TP·X_SIGNAL)은 10분 뒤부터."""
        return reason in PROTECTIVE_EXITS or held_min >= self.lim.min_hold_min

    def size(self, *, equity: float, slots: int, price: float, risk_per_share: float, risk_cap: float,
             liquidity_value: float | None, liq_frac: float) -> tuple[int, str]:
        """D_COMMON §6 + 판정표 ③ 3.3: 슬롯 목표의 90~110% 정수 주 → 1건 위험 상한 → 유동성 상한.
        (수량, 사유) — 수량 0 이면 사유가 건너뛴 이유."""
        slot = equity / slots
        qty = int(slot * 1.10 // price)
        note = ""
        if qty == 0:
            if price <= self.lim.max_one_share_weight * equity:
                qty, note = 1, "ONE_SHARE_OVER"
            else:
                return 0, "ONE_SHARE_TOO_BIG"
        elif qty * price < slot * 0.90:
            note = "ONE_SHARE_UNDER" if qty == 1 else "UNDER_90"
        if risk_per_share > 0:
            qmax = int(risk_cap * equity // risk_per_share)
            if qmax < qty:
                if qmax <= 0:
                    return 0, "RISK_CAP"
                qty, note = qmax, "RISK_CAP_REDUCED"
        if liquidity_value is not None:
            qliq = int(liq_frac * liquidity_value // price)
            if qliq < qty:
                if qliq <= 0:
                    return 0, "LIQUIDITY_CAP"
                qty, note = qliq, "LIQUIDITY_REDUCED"
        return qty, note
