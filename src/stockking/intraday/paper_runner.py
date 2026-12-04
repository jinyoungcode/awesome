"""장중 러너 MVP — 모의 계좌 데이트레이딩 (D-063·D-064, paper 전용).

웹소켓 체결(feed.Recorder) → 1분봉(누적 차분 거래량·incomplete) → D01(우선)·D02 신호(strategies.py)
→ 관문(OrderRouter·RiskGate, D-028) → 모의 주문(시장성 지정가) → 체결 조회 → 손절·목표·15:10/15:15 청산 → 감사 로그.

D-064 축소안:
 (a) 12/7 은 D01 만. 전략 사용 여부는 strategies_enabled.json(D-066: 백테스트 판정으로 켜고 끔)
 (b) 관심 종목 = 전날 고른 후보 40(지수 대용 ETF 2 포함) 안에서 09:15 에 RVOL15 상위 15 (D_COMMON §2 와 다름)
 (c) 진입 = 현재가 + 1틱 지정가(상한 신호 봉 종가 × 1.005), 30초 미체결 취소. 목표가·손절은 체결가 감시로 판단해
     그때 매도 주문(걸어 두는 지정가 매도 없음 — 손절과 겹치는 취소 처리를 없앰)
 (d) R11 시장 급락 필터 = 069500·229200 당일 시가 대비 −1.5%
 (e) incomplete 봉으로는 진입하지 않음(REST 보정은 정식 러너, 12/16)
fail-closed: 처리 중 예외·주문 응답 이상·체결 조회 연속 실패 → 그날 신규 진입 중단(halt). 청산·마감은 계속 시도.
시세 30초 끊김 → 신규 진입 일시 중지(R9). 재시작하면 그날은 청산만(신규 진입 없음).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from ..audit import Journal
from ..config import TradingMode
from ..domain import AccountSnapshot, OrderRequest, OrderStatus, OrderType, Position, Side
from ..execution import OrderRouter
from ..krx import marketable_sell_limit, tick_size
from ..risk import KillSwitch, RiskGate
from ..risk.stages import limits_for, resolve_stage
from .strategies import D01Day, D01Params, D02Day, D02Params, DayState, MBar, Signal, floor_tick

ETF_PROXY = {"KOSPI": "069500", "KOSDAQ": "229200"}

# D_COMMON §1·§9 (MVP 에 넣은 것)
SLOTS = 5
MAX_D_POSITIONS = 3                 # R5
MAX_ENTRIES_PER_STRATEGY = 4        # R6
MAX_ENTRIES_TOTAL = 8               # R6
INTERNAL_DAY_STOP = -0.02           # R7 매매팀 내부 한도: D 손익 −2% → 신규 진입 중단
DAY_LIMIT = -0.05                   # R7 D-028 T0·모의: −5% → 신규 중단 + 보유 청산
STALE_SEC = 30                      # R9
MARKET_DROP = -0.015                # R11
MIN_HOLD_MIN = 10                   # R2
ENTRY_START, ENTRY_END = "09:15", "14:30"   # R4
NO_NEW_AFTER, FLAT_BY = "15:10", "15:15"    # R3
ENTRY_TIMEOUT_SEC = 30
EXIT_RETRY_SEC = 60
POLL_SEC_ACTIVE, POLL_SEC_IDLE = 3, 30
POLL_FAIL_HALT = 5
GAP_RANGE = (-0.06, 0.08)           # D_COMMON §2 ②
RVOL_MIN, WATCH_N = 2.0, 15
TARGET_HIT, PROTECT_MIN, PROTECT_GAP = 0.05, 0.03, 0.02    # §9
COST_RATE_EST = 0.0015 * 2 + 0.002  # 손익 추정용 왕복(수수료 0.15%×2 + 매도세 0.20%)


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


@dataclass
class Pos:
    symbol: str
    strategy: str
    qty: int
    entry: float
    stop: float
    target: int
    entry_time: str                 # "HH:MM:SS"
    r: float
    be_done: bool = False


@dataclass
class Working:
    cid: str
    odno: str
    org: str
    symbol: str
    side: str                       # BUY | SELL
    qty: int
    limit: int
    sent_at: str                    # ISO
    kind: str                       # entry | exit
    reason: str                     # E_D01 / X_STOP …
    strategy: str = ""
    sig: dict = field(default_factory=dict)
    filled: int = 0
    avg: float = 0.0
    cancel_sent: bool = False
    done: bool = False


class PaperRunner:
    def __init__(self, broker, journal: Journal, candidates: dict, capital: int, now, state_path: Path,
                 alert=None, enabled: frozenset = frozenset({"D01"}), d01: D01Params = D01Params(), d02: D02Params = D02Params(),
                 log=print) -> None:
        if not getattr(broker, "is_paper", False):
            raise PermissionError("장중 러너 MVP 는 모의 계좌 전용입니다(D-064)")
        self.broker, self.journal, self.now, self.log = broker, journal, now, log
        self.alert = alert or (lambda msg: None)
        self.capital = int(capital)
        self.target = self.capital // SLOTS
        self.cand = {s: c for s, c in candidates["symbols"].items()}
        self.markets = {s: c.get("market", "") for s, c in self.cand.items()}
        self.enabled, self.p01, self.p02 = frozenset(enabled), d01, d02
        self.state_path = state_path
        self.days: dict[str, DayState] = {s: DayState(s, c.get("prev_close")) for s, c in self.cand.items()}
        self.d01: dict[str, D01Day] = {s: D01Day(d01) for s in self.cand}
        self.d02days: dict[str, D02Day] = {s: D02Day(d02) for s in self.cand}
        self.last_px: dict[str, int] = {}
        self.day_open: dict[str, int] = {}
        self.last_cum: dict[str, int] = {}
        self.last_tick_at: datetime | None = None
        self.next_minute = "09:00"
        self.watch: list[str] = []
        self.rvol: dict[str, float] = {}
        self.positions: dict[str, Pos] = {}
        self.working: list[Working] = []
        self.entries = {"D01": 0, "D02": 0}
        self.per_stock: dict[str, int] = {}
        self.realized = 0.0
        self.slippage: list[dict] = []
        self.halted: str | None = None
        self.hit5 = False
        self.peak_pnl = 0.0
        self.protect: float | None = None
        self.after_protect_break = False
        self._last_poll: datetime | None = None
        self._poll_fail = 0
        self._time_exit_done = False
        self._eod_done = False
        gate = RiskGate(replace(limits_for(resolve_stage()), require_stop_for_buy=True, allow_market_orders=False),
                        kill_switch=KillSwitch())
        self.router = OrderRouter(broker, gate, journal, TradingMode.PAPER)
        if state_path.exists():
            self._load()
            self.halt("RESTART: 같은 날 재시작 — 신규 진입 없이 청산만")

    # ------------------------------------------------------------ 상태·기록
    def _save(self) -> None:
        st = {"positions": {s: p.__dict__ for s, p in self.positions.items()},
              "working": [w.__dict__ for w in self.working if not w.done],
              "entries": self.entries, "per_stock": self.per_stock, "realized": self.realized,
              "halted": self.halted, "watch": self.watch}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.state_path)

    def _load(self) -> None:
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.positions = {s: Pos(**p) for s, p in st.get("positions", {}).items()}
        self.working = [Working(**w) for w in st.get("working", [])]
        self.entries.update(st.get("entries", {}))
        self.per_stock = st.get("per_stock", {})
        self.realized = st.get("realized", 0.0)
        self.watch = st.get("watch", [])

    def halt(self, why: str) -> None:
        if self.halted:
            return
        self.halted = why
        self.journal.write("intraday_halt", reason=why)
        self.log(f"[신규 진입 중단] {why}")
        self.alert(f"장중 러너 신규 진입 중단: {why}")
        self._save()

    # ------------------------------------------------------------ 시세
    def on_tick(self, t) -> None:
        self.last_px[t.symbol] = t.price
        self.last_tick_at = self.now()
        if t.day_open:
            self.day_open[t.symbol] = t.day_open
        p = self.positions.get(t.symbol)
        if p is None or self._exit_working(t.symbol):
            return
        try:
            self._manage_position(p, t.price)
        except Exception as e:      # noqa: BLE001
            self.halt(f"EXCEPTION(position): {e!r}")

    def _manage_position(self, p: Pos, px: int) -> None:
        now = self.now()
        if px <= p.stop:
            self._send_exit(p, "X_STOP", px)
            return
        if not p.be_done and px >= p.entry + p.r:
            p.stop = max(p.stop, p.entry * (self.p01.be_mult if p.strategy == "D01" else self.p02.be_mult))
            p.be_done = True
            self._save()
        held_min = (now - datetime.combine(now.date(), datetime.strptime(p.entry_time, "%H:%M:%S").time(),
                                           tzinfo=now.tzinfo)).total_seconds() / 60
        if px >= p.target and held_min >= MIN_HOLD_MIN:
            self._send_exit(p, "X_TP", px)

    # ------------------------------------------------------------ 루프
    def on_loop(self) -> None:
        now = self.now()
        hm = _hm(now)
        try:
            self._close_minutes(now)
        except Exception as e:      # noqa: BLE001
            self.halt(f"EXCEPTION(bars): {e!r}")
        try:
            self._poll(now)
        except Exception as e:      # noqa: BLE001
            self._poll_fail += 1
            self.log(f"  체결 조회 실패 {self._poll_fail}회: {e!r}")
            if self._poll_fail >= POLL_FAIL_HALT:
                self.halt(f"체결 조회 {POLL_FAIL_HALT}회 연속 실패")
        try:
            self._day_pnl_rules()
            if hm >= NO_NEW_AFTER and not self._time_exit_done:
                self._time_exit_done = True
                for p in list(self.positions.values()):
                    if not self._exit_working(p.symbol):
                        self._send_exit(p, "X_TIME", self.last_px.get(p.symbol, int(p.entry)))
            if hm >= FLAT_BY and not self._eod_done and (self.positions or self.working_open()):
                self._eod(now)
        except Exception as e:      # noqa: BLE001
            self.halt(f"EXCEPTION(loop): {e!r}")

    def working_open(self) -> list[Working]:
        return [w for w in self.working if not w.done]

    def _exit_working(self, sym: str) -> bool:
        return any(w.symbol == sym and w.kind == "exit" and not w.done for w in self.working)

    def stale(self, now: datetime) -> bool:
        return self.last_tick_at is None or (now - self.last_tick_at).total_seconds() > STALE_SEC

    # ------------------------------------------------------------ 분봉 마감 → 신호
    def _close_minutes(self, now: datetime) -> None:
        if now.second < 2:
            return
        cur = _hm(now)
        while self.next_minute < cur and self.next_minute <= "15:19":
            m = self.next_minute
            self._close_minute(m)
            h, mi = int(m[:2]), int(m[3:]) + 1
            self.next_minute = f"{h + mi // 60:02d}:{mi % 60:02d}"

    bar_source = None   # callable(sym, "HH:MM:00") -> feed.Bar | None, incomplete 집합은 incomplete_source

    def _mbar(self, sym: str, m: str) -> MBar | None:
        b = self.bar_source(sym, f"{m}:00") if self.bar_source else None
        if b is None:
            return None
        cum = b.cum_value
        prev = self.last_cum.get(sym)
        value = None
        if cum is not None:
            value = cum - prev if prev is not None else cum
            self.last_cum[sym] = cum
        inc = bool(self.incomplete_source(sym, f"{m}:00")) if self.incomplete_source else False
        return MBar(m, b.open, b.high, b.low, b.close, b.volume + getattr(b, "missed_volume", 0), value, inc)

    incomplete_source = None

    def _close_minute(self, m: str) -> None:
        sigs: list[Signal] = []
        for sym, st in self.days.items():
            mb = self._mbar(sym, m)
            if mb is None:
                continue
            st.add(mb)
            if sym in ETF_PROXY.values() or sym not in self.watch:
                continue
            if "D01" in self.enabled:
                d = self.d01[sym]
                was = d.excluded
                s = d.on_bar(st)
                if s:
                    sigs.append(s)
                if d.excluded and not was:      # 대표PC 12/6 제안: 0건 이유를 남긴다
                    self.journal.write("intraday_d01_status", symbol=sym, bar=m, status="EXCLUDED", reason=d.excluded,
                                       or_high=d.or_high, or_low=d.or_low)
            if "D02" in self.enabled:
                s2 = self.d02days[sym].on_bar(st)
                if s2:
                    sigs.append(s2)
        if m == "09:14":
            self._select_watch()
            self._correct_or_bars()
        if m == self.p01.entry_deadline and "D01" in self.enabled:
            for sym in self.watch:
                d, st = self.d01[sym], self.days[sym]
                if d.fired or d.excluded:
                    continue
                after = [b for b in st.bars if b.t >= "09:15"]
                self.journal.write("intraday_d01_status", symbol=sym, bar=m, status="NO_SIGNAL",
                                   or_high=d.or_high, or_low=d.or_low,
                                   max_close=max((b.close for b in after), default=None),
                                   max_value_ratio=round(max((b.val for b in after), default=0) / d.or_avg_value, 2)
                                   if d.or_avg_value else None,
                                   closes_above_or=sum(1 for b in after if d.or_high and b.close > d.or_high))
        for s in sorted(sigs, key=lambda x: (-self.rvol.get(x.symbol, 0), x.symbol)):
            self.journal.write("intraday_signal", strategy=s.strategy, symbol=s.symbol, bar=s.bar, close=s.close,
                               vwap=round(s.vwap, 2), info=s.info)
            self._try_entry(s)

    def _select_watch(self) -> None:
        rows, screened = [], []
        for sym, c in self.cand.items():
            if sym in ETF_PROXY.values():
                continue
            st = self.days[sym]
            early = [b for b in st.bars if b.t <= "09:14"]
            if not early or not c.get("rvol_base") or not c.get("prev_close"):
                continue
            # 09:00~09:14 거래대금 = 09:14 까지 누적 거래대금(REST 기준값과 같은 정의)
            v15 = self.last_cum.get(sym) if early[-1].value is not None else sum(b.val for b in early)
            rv = (v15 or 0) / c["rvol_base"]
            op = self.day_open.get(sym) or early[0].open
            gap = op / c["prev_close"] - 1
            self.rvol[sym] = rv
            ok = GAP_RANGE[0] <= gap <= GAP_RANGE[1] and rv >= RVOL_MIN
            screened.append({"symbol": sym, "rvol15": round(rv, 2), "gap": round(gap, 4),
                             "pass": ok, "why": "" if ok else ("GAP" if rv >= RVOL_MIN else "RVOL")})
            if ok:
                rows.append((rv, sym, gap))
        rows.sort(key=lambda r: (-r[0], r[1]))
        if not self.watch:                              # 재시작 시에는 저장된 목록 유지
            self.watch = [s for _, s, _ in rows[:WATCH_N]]
        self.journal.write("intraday_watchlist", watch=self.watch,
                           detail=[{"symbol": s, "rvol15": round(r, 2), "gap": round(g, 4)} for r, s, g in rows[:WATCH_N]],
                           screened=sorted(screened, key=lambda x: -x["rvol15"]),
                           no_data=[s for s in self.cand if s not in ETF_PROXY.values()
                                    and not any(b.t <= "09:14" for b in self.days[s].bars)])
        self.log(f"관심 종목 {len(self.watch)}개: {', '.join(self.watch)}")
        self._save()

    rest_minutes = None   # callable(sym) -> [{"time": "HH:MM", open…cum_value}] 당일 REST 분봉(RT3 보정)

    def _correct_or_bars(self) -> None:
        """RT3(매매팀 D01 §11.3): 관심 종목의 OR 구간(09:00~09:14) 봉이 incomplete·결측이면 REST 당일 분봉으로 바꾼다.
        실시간 첫 봉은 장전 시간외 누적·체결 누락 때문에 거의 늘 incomplete 로 표시되므로, 보정 없이는 D01 이 매일 제외된다
        (12/3 재생에서 확인). 보정 실패면 그대로 두어 D01 이 OR_INCOMPLETE 로 그날 건너뜀."""
        end = f"09:{self.p01.or_minutes - 1:02d}" if self.p01.or_minutes <= 60 else "09:59"
        for sym in self.watch:
            st = self.days[sym]
            orb = [b for b in st.bars if "09:00" <= b.t <= end]
            if len(orb) >= self.p01.or_minutes and not any(b.incomplete for b in orb):
                continue
            if self.rest_minutes is None:
                self.journal.write("intraday_or_correction", symbol=sym, ok=False, reason="REST 보정 경로 없음")
                continue
            try:
                rows = [r for r in self.rest_minutes(sym) if "09:00" <= r["time"] <= end]
            except Exception as e:      # noqa: BLE001
                self.journal.write("intraday_or_correction", symbol=sym, ok=False, reason=repr(e)[:200])
                continue
            if len(rows) < self.p01.or_minutes:
                self.journal.write("intraday_or_correction", symbol=sym, ok=False, reason=f"REST 봉 {len(rows)}개")
                continue
            new = DayState(sym, st.prev_close)
            prev = None
            for r in rows:
                cum = r.get("cum_value")
                val = (cum - prev if prev is not None else cum) if cum else None
                prev = cum if cum else prev
                new.add(MBar(r["time"], r["open"], r["high"], r["low"], r["close"], r["volume"], val, False))
            for b in st.bars:
                if b.t > end:
                    new.add(b)
            self.days[sym] = new
            if prev:
                self.last_cum[sym] = max(prev, self.last_cum.get(sym, 0))
            self.journal.write("intraday_or_correction", symbol=sym, ok=True, bars=len(rows),
                               replaced_incomplete=sum(1 for b in orb if b.incomplete), missing=self.p01.or_minutes - len(orb))

    # ------------------------------------------------------------ 진입
    def _skip(self, s: Signal, why: str) -> None:
        self.journal.write("intraday_skip", strategy=s.strategy, symbol=s.symbol, bar=s.bar, reason=why)

    def _try_entry(self, s: Signal) -> None:
        now = self.now()
        hm = _hm(now)
        if self.halted:
            return self._skip(s, f"HALT {self.halted}")
        if self.stale(now):
            return self._skip(s, "DATA_STALE")
        if not (ENTRY_START <= s.bar and hm < NO_NEW_AFTER and s.bar <= ENTRY_END):
            return self._skip(s, "WINDOW")
        if self.after_protect_break and len(self.positions) >= 1:
            return self._skip(s, "PROTECT_BREAK_ONE_POSITION")
        if self.hit5 and self.rvol.get(s.symbol, 0) < 3.0:
            return self._skip(s, "AFTER_5PCT_RVOL<3")
        if self._market_drop(self.markets.get(s.symbol, "")):
            return self._skip(s, "R11_MARKET_DROP")
        if s.symbol in self.positions or any(w.symbol == s.symbol and not w.done for w in self.working):
            return self._skip(s, "ALREADY_IN")
        n_open = len(self.positions) + len([w for w in self.working_open() if w.kind == "entry"])
        if n_open >= MAX_D_POSITIONS:
            return self._skip(s, "R5_MAX_POSITIONS")
        if self.entries.get(s.strategy, 0) >= MAX_ENTRIES_PER_STRATEGY or sum(self.entries.values()) >= MAX_ENTRIES_TOTAL:
            return self._skip(s, "R6_MAX_ENTRIES")
        if self.per_stock.get(s.symbol, 0) >= 2:
            return self._skip(s, "R1_ROUNDTRIP")
        last = self.last_px.get(s.symbol)
        if not last:
            return self._skip(s, "NO_PRICE")
        if s.strategy == "D01":
            cap = floor_tick(s.close * 1.005)
            limit = last + tick_size(last)
            if limit > cap:
                return self._skip(s, f"PRICE_ABOVE_CAP {limit}>{cap}")
            stop = self.d01[s.symbol].stop_for(limit)
            target = self.d01[s.symbol].target_for(limit)
        else:
            d = self.d02days[s.symbol]
            limit = d.entry_limit(s)
            stop, target = d.stop_for(limit, s), d.target_for(limit, s)
        qty = self._size(limit)
        if qty <= 0:
            return self._skip(s, "SIZE_ZERO")
        risk_cap = self.capital * (0.005 if self.hit5 else (0.0025 if self.after_protect_break else 0.02))
        if (limit - stop) * qty > risk_cap:
            return self._skip(s, f"R8_TRADE_RISK {(limit - stop) * qty:,.0f}>{risk_cap:,.0f}")
        o = OrderRequest(s.symbol, Side.BUY, qty, OrderType.LIMIT, int(limit), s.strategy, stop_price=float(stop),
                         order_target=self.target)
        routed = self.router.submit(o, self._snapshot(), reference_price=last)
        if routed.status is not OrderStatus.SUBMITTED:
            self._skip(s, f"REJECTED {routed.message}")
            if routed.status is OrderStatus.REJECTED_BY_BROKER:
                self.halt(f"주문 응답 이상(진입): {routed.message}")
            return
        org = ((getattr(self.broker, "last_response", {}) or {}).get("output") or {}).get("KRX_FWDG_ORD_ORGNO", "")
        self.working.append(Working(o.client_order_id, routed.broker_order_id or "", org, s.symbol, "BUY", qty,
                                    int(limit), now.isoformat(), "entry", f"E_{s.strategy}", s.strategy,
                                    {"stop": stop, "target": target, "bar": s.bar, "close": s.close}))
        self.entries[s.strategy] = self.entries.get(s.strategy, 0) + 1
        self.per_stock[s.symbol] = self.per_stock.get(s.symbol, 0) + 1
        self.journal.write("intraday_entry_sent", strategy=s.strategy, symbol=s.symbol, qty=qty, limit=int(limit),
                           stop=round(stop, 2), target=target, client_order_id=o.client_order_id)
        self._save()

    def _size(self, price: int) -> int:
        q = self.target // price
        for cand in (q, q + 1):
            if cand > 0 and 0.90 * self.target <= cand * price <= 1.10 * self.target:
                return cand
        return 0

    def _market_drop(self, market: str) -> bool:
        mk = [market] if market in ETF_PROXY else list(ETF_PROXY)     # 시장 모르면 둘 다 확인(보수적)
        for m in mk:
            e = ETF_PROXY[m]
            if e in self.last_px and self.day_open.get(e):
                if self.last_px[e] / self.day_open[e] - 1 <= MARKET_DROP:
                    return True
        return False

    def _snapshot(self) -> AccountSnapshot:
        reserved = sum(w.limit * (w.qty - w.filled) for w in self.working_open() if w.side == "BUY")
        invested = sum(p.entry * p.qty for p in self.positions.values())
        cash = int(self.capital + self.realized - invested - reserved)
        pos = {s: Position(s, p.qty, p.entry) for s, p in self.positions.items()}
        prices = {s: self.last_px.get(s, int(p.entry)) for s, p in self.positions.items()}
        prices.update({s: v for s, v in self.last_px.items()})
        return AccountSnapshot(cash, pos, prices, self.capital, principal=self.capital)

    # ------------------------------------------------------------ 청산
    def _send_exit(self, p: Pos, reason: str, ref: int) -> None:
        limit = marketable_sell_limit(ref) if reason != "X_TP" else int(p.target)
        o = OrderRequest(p.symbol, Side.SELL, p.qty, OrderType.LIMIT, limit, p.strategy, exit_reason=reason)
        routed = self.router.submit(o, self._snapshot(), reference_price=ref)
        now = self.now()
        self.journal.write("intraday_exit_sent", symbol=p.symbol, reason=reason, qty=p.qty, limit=limit,
                           status=routed.status.value, message=routed.message, client_order_id=o.client_order_id)
        if routed.status is OrderStatus.SUBMITTED:
            org = ((getattr(self.broker, "last_response", {}) or {}).get("output") or {}).get("KRX_FWDG_ORD_ORGNO", "")
            self.working.append(Working(o.client_order_id, routed.broker_order_id or "", org, p.symbol, "SELL", p.qty,
                                        limit, now.isoformat(), "exit", reason, p.strategy))
        else:
            self.alert(f"청산 주문 거부 {p.symbol} {reason}: {routed.message}")
            self.halt(f"청산 주문 거부: {p.symbol} {routed.message}")
        self._save()

    def _eod(self, now: datetime) -> None:
        """15:15 잔량: 미체결 주문 취소 후 남은 보유를 시장성 지정가(× 0.98)로 다시 매도하고 보고(R3·X_EOD)."""
        self._eod_done = True
        for w in self.working_open():
            if not w.cancel_sent:
                self._cancel(w)
        self._poll(now, force=True)
        left = list(self.positions.values())
        for p in left:
            if not self._exit_working(p.symbol):
                self._send_exit(p, "X_EOD", self.last_px.get(p.symbol, int(p.entry)))
        if left:
            self.alert("15:15 잔량 청산 재주문: " + ", ".join(f"{p.symbol} {p.qty}주" for p in left))

    def _cancel(self, w: Working) -> None:
        r = self.broker.cancel_order(w.odno, w.symbol, 0, krx_org_no=w.org or None)
        w.cancel_sent = True
        self.journal.write("intraday_cancel", client_order_id=w.cid, broker_order_id=w.odno, accepted=r.accepted,
                           message=r.message)

    # ------------------------------------------------------------ 체결 조회
    def _poll(self, now: datetime, force: bool = False) -> None:
        open_w = self.working_open()
        gap = POLL_SEC_ACTIVE if open_w else POLL_SEC_IDLE
        if not force and self._last_poll and (now - self._last_poll).total_seconds() < gap:
            return
        if not open_w:
            self._last_poll = now
            return
        rows = {r["odno"].lstrip("0"): r for r in self.broker.inquire_daily_orders(now.strftime("%Y%m%d"))}
        self._last_poll = now
        self._poll_fail = 0
        for w in open_w:
            r = rows.get(w.odno.lstrip("0"))
            age = (now - datetime.fromisoformat(w.sent_at)).total_seconds()
            if r:
                self._apply_fill(w, int(r["filled_qty"]), float(r["avg_price"]), now)
                finished = r["filled_qty"] >= w.qty or r["canceled"]
            else:
                finished = False
            if finished:
                w.done = True
                if w.kind == "entry" and w.filled == 0:
                    self.journal.write("intraday_entry_unfilled", symbol=w.symbol, client_order_id=w.cid)
                continue
            if w.kind == "entry" and age >= ENTRY_TIMEOUT_SEC and not w.cancel_sent:
                self._cancel(w)
            elif w.kind == "exit" and age >= EXIT_RETRY_SEC and not w.cancel_sent:
                self._cancel(w)               # 다음 조회에서 취소 확인 → 남은 보유는 아래에서 다시 청산
                self.alert(f"청산 {EXIT_RETRY_SEC}초 미체결 {w.symbol} {w.reason} — 취소 후 재주문")
        # 취소가 끝난 청산 뒤에 남은 보유는 다시 청산
        for p in list(self.positions.values()):
            if not self._exit_working(p.symbol) and any(w.symbol == p.symbol and w.kind == "exit" for w in self.working):
                self._send_exit(p, "X_EOD" if _hm(now) >= FLAT_BY else "X_RETRY",
                                self.last_px.get(p.symbol, int(p.entry)))
        self._save()

    def _apply_fill(self, w: Working, cum_qty: int, avg: float, now: datetime) -> None:
        dq = cum_qty - w.filled
        if dq <= 0:
            return
        w.filled, w.avg = cum_qty, avg
        if w.side == "BUY":
            p = self.positions.get(w.symbol)
            if p is None:
                stop = self.d01[w.symbol].stop_for(avg) if w.strategy == "D01" else \
                    max(avg * (1 - self.p02.max_stop_pct), w.sig["stop"])
                target = self.d01[w.symbol].target_for(avg) if w.strategy == "D01" else w.sig["target"]
                self.positions[w.symbol] = Pos(w.symbol, w.strategy, cum_qty, avg, stop, target,
                                               now.strftime("%H:%M:%S"), avg - stop)
            else:
                p.qty, p.entry = cum_qty, avg
            sc = w.sig.get("close")
            slip = round(avg / sc - 1, 5) if sc else None      # 매매팀 12/4: 체결가 − 신호 봉 종가(슬리피지 검증)
            self.slippage.append({"symbol": w.symbol, "strategy": w.strategy, "signal_close": sc, "fill": avg,
                                  "slip": slip})
            self.journal.write("intraday_fill", side="BUY", symbol=w.symbol, qty=dq, cum_qty=cum_qty, avg=avg,
                               signal_close=sc, slip_vs_signal=slip, client_order_id=w.cid)
        else:
            p = self.positions.get(w.symbol)
            if p is None:
                return
            pnl = (avg - p.entry) * dq - (avg + p.entry) * dq * 0.0015 - avg * dq * 0.002
            self.realized += pnl
            p.qty -= dq
            self.journal.write("intraday_fill", side="SELL", symbol=w.symbol, qty=dq, avg=avg, reason=w.reason,
                               pnl_est=round(pnl), client_order_id=w.cid)
            if p.qty <= 0:
                del self.positions[w.symbol]

    # ------------------------------------------------------------ 일 손익 규칙(R7·§9)
    def day_pnl(self) -> float:
        unreal = sum((self.last_px.get(s, p.entry) - p.entry) * p.qty - p.entry * p.qty * COST_RATE_EST
                     for s, p in self.positions.items())
        return (self.realized + unreal) / self.capital

    def _day_pnl_rules(self) -> None:
        pnl = self.day_pnl()
        if pnl <= DAY_LIMIT:
            self.halt(f"R7 일중 한도 {pnl:.2%}")
            for p in list(self.positions.values()):
                if not self._exit_working(p.symbol):
                    self._send_exit(p, "X_KILL", self.last_px.get(p.symbol, int(p.entry)))
            return
        if pnl <= INTERNAL_DAY_STOP:
            self.halt(f"R7 내부 한도 {pnl:.2%}")
        if pnl >= TARGET_HIT and not self.hit5:
            self.hit5 = True
            for p in self.positions.values():
                p.stop = max(p.stop, p.entry * 1.007)
            self.journal.write("intraday_target_hit", pnl=round(pnl, 4))
        if self.hit5:
            self.peak_pnl = max(self.peak_pnl, pnl)
            self.protect = max(PROTECT_MIN, self.peak_pnl - PROTECT_GAP)
            if pnl < self.protect and self.positions and not self.after_protect_break:
                self.after_protect_break = True
                self.journal.write("intraday_protect_break", pnl=round(pnl, 4), protect=round(self.protect, 4))
                for p in list(self.positions.values()):
                    if not self._exit_working(p.symbol):
                        self._send_exit(p, "X_PROTECT", self.last_px.get(p.symbol, int(p.entry)))

    def summary(self) -> dict:
        sl = [x["slip"] for x in self.slippage if x["slip"] is not None]
        return {"watch_n": len(self.watch), "watch": self.watch, "enabled": sorted(self.enabled),
                "slippage_vs_signal": {"n": len(sl), "avg": round(sum(sl) / len(sl), 5) if sl else None,
                                       "rows": self.slippage},
                "entries": self.entries, "realized_est": round(self.realized),
                "pnl_pct": round(self.day_pnl(), 4), "open_positions": list(self.positions), "halted": self.halted}
