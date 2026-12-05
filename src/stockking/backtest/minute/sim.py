"""분봉 포트폴리오 모의 체결 (D_COMMON §1·§4·§6·§9, EVALUATION GD9, 판정표 ① 1.3·③).

한 거래일을 분 단위로 진행한다. 같은 분 안 처리 순서(결정론):
  1) 미체결 진입 주문 체결 판정(시장성: 다음 봉 시가 + 슬리피지, 상한 초과면 취소 / 지정가: 1틱 관통)
  2) 보유 포지션: 예약된 시장가 청산 → 15:10 시간 청산 → 손절(먼저) → 익절(진입 10분 뒤, 1틱 관통) → +1R 본전 손절
  3) 전략 상태에 봉 추가, 신호 판정 (봉이 닫힌 뒤)
  4) 평가 손익(실현 + 미실현 − 비용) → D-028 한도·내부 −2%·+5% 규칙(§9)
  5) 신호 → 관문(IntradayRules) → 수량 → 다음 분 주문
종목은 종목코드 순으로, 신호는 전략 순서 → 전략별 순위 키로 처리한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...intraday.strategies import DayState, MBar
from ...krx import tick_size
from .data import Prepared, hm_to_min, min_to_hm, KOSPI_PROXY, KOSDAQ_PROXY
from .rules import DayCounters, IntradayLimits, IntradayRules

T_CLOSE_EXIT = hm_to_min("15:10")


@dataclass(frozen=True)
class CostConfig:
    commission: float = 0.0015     # 편도 (D-045·D-063)
    sell_tax: float = 0.0020       # 매도세
    slip_large: float = 0.0005     # 시장성 편도 슬리피지: KOSPI200 (D-063 기본)
    slip_other: float = 0.0010     # KOSDAQ150·그 밖 (D-063 기본)
    label: str = "D-063 기본"

    def slip(self, market: str) -> float:
        return self.slip_large if market == "K200" else self.slip_other

    def scaled(self, slip_mult: float = 1.0, fee_mult: float = 1.0, label: str | None = None) -> "CostConfig":
        return CostConfig(self.commission * fee_mult, self.sell_tax * fee_mult, self.slip_large * slip_mult,
                          self.slip_other * slip_mult, label or self.label)


COSTS_D063 = CostConfig()
COSTS_DCOMMON = CostConfig(slip_large=0.0010, slip_other=0.0020, label="D_COMMON §5 (0.10/0.20)")


@dataclass(frozen=True)
class SimConfig:
    capital: float = 10_000_000
    slots: int = 5
    costs: CostConfig = COSTS_D063
    delay_min: int = 0                 # 스트레스: 진입 1분 늦게
    liq_frac: float = 0.05             # 1회 주문 ≤ 직전 15분 평균 1분 거래대금의 5%
    limits: IntradayLimits = IntradayLimits()
    warn_limit: float = 0.03           # J8: −3% 일중 한도 '발동'(도달) 일수 집계
    r11: bool = True
    r11_drop: float = -0.015
    target_rules: bool = True          # D_COMMON §9 (+5% 도달 후 규칙, 고정값)
    reach: float = 0.05
    floor_min: float = 0.03
    floor_gap: float = 0.02
    reach_be_mult: float = 1.007
    reach_risk: float = 0.005
    breach_risk: float = 0.0025
    reach_rvol: float = 3.0
    universe: str = "base"             # base: D_COMMON §2 전체 / v4: 축소 유니버스(전일 거래대금 상위 38 → RVOL15 상위 15)
    label: str = "base"


@dataclass
class Pos:
    strategy: str
    adapter: object
    obj: object
    symbol: str
    market: str
    rvol: float
    sig_t: str
    entry_m: int
    entry_ref: float
    entry_px: float
    qty: int
    stop: float
    stop0: float
    target: float
    R: float
    buy_comm: float
    size_note: str
    after_reach: bool
    after_breach: bool
    be_done: bool = False
    exit_from: int | None = None
    exit_reason: str = ""
    hi: float = 0.0
    lo: float = 1e18


@dataclass
class Order:
    adapter: object
    obj: object
    sig: object
    symbol: str
    market: str
    rvol: float
    kind: str           # market | limit
    start_m: int
    end_m: int
    limit: int | None
    qty: int
    size_note: str
    sig_m: int


@dataclass
class SimResult:
    trades: list[dict] = field(default_factory=list)
    daily: list[dict] = field(default_factory=list)
    rejects: dict = field(default_factory=dict)
    signals: int = 0
    final_equity: float = 0.0


def _mbars(prep: Prepared, d: str) -> dict[str, list[MBar]]:
    cache = prep.__dict__.setdefault("_mbars", {})
    if d not in cache:
        cache[d] = {s: [MBar(*b) for b in bl] for s, bl in prep.bars.get(d, {}).items()}
        if len(cache) > 400:
            cache.pop(next(iter(cache)))
    return cache[d]


def _index_drop(prep: Prepared, d: str) -> dict[str, dict[int, float]]:
    """지수 대용 ETF 분별 '당일 시가 대비 등락' (R11)."""
    out = {}
    for s, bl in prep.index_bars.get(d, {}).items():
        if not bl:
            continue
        o = bl[0][1]
        out[s] = {hm_to_min(b[0]): b[4] / o - 1 for b in bl}
    return out


def simulate(prep: Prepared, adapters: list, days: list[str], cfg: SimConfig) -> SimResult:
    rules = IntradayRules(cfg.limits)
    res = SimResult()
    equity = cfg.capital
    rej = res.rejects

    def bump(k):
        rej[k] = rej.get(k, 0) + 1

    for d in days:
        picks = (prep.picks_v4 if cfg.universe == "v4" else prep.picks).get(d, [])
        mb = _mbars(prep, d)
        day_start = equity
        realized = 0.0
        cnt = DayCounters()
        positions: dict[str, Pos] = {}
        orders: dict[str, Order] = {}
        stats = {"date": d, "start_equity": day_start, "peak": 0.0, "trough": 0.0, "reach_t": "", "touch3": False,
                 "halted": False, "soft": False, "breaches": 0, "entries": 0, "signals": 0, "picks": len(picks)}
        reached = breached = False
        above_floor = True
        floor = None
        idx_drop = _index_drop(prep, d) if cfg.r11 else {}
        idx_last = {k: 0.0 for k in idx_drop}

        syms = []
        for p in picks:
            bl = mb.get(p.symbol)
            if not bl:
                continue
            st = DayState(p.symbol, p.prev_close)
            objs = [(a, a.new_day(p.symbol, p.prev_close)) for a in adapters]
            syms.append((p, bl, st, objs))
        by_min: dict[int, list] = {}
        for k, (p, bl, st, objs) in enumerate(syms):
            for i, b in enumerate(bl):
                by_min.setdefault(hm_to_min(b.t), []).append((k, i))
        last_close: dict[str, float] = {}

        def close_pos(pos: Pos, m: int, ref: float, reason: str, slipped: bool):
            nonlocal realized, equity
            slip = cfg.costs.slip(pos.market) if slipped else 0.0
            px = ref * (1 - slip)
            gross_sell = px * pos.qty
            comm = gross_sell * cfg.costs.commission
            tax = gross_sell * cfg.costs.sell_tax
            cost_basis = pos.entry_px * pos.qty + pos.buy_comm
            net = gross_sell - comm - tax - cost_basis
            realized += net
            equity += net
            ev = pos.entry_ref * pos.qty
            res.trades.append({
                "date": d, "strategy": pos.strategy, "symbol": pos.symbol, "market": pos.market,
                "rvol15": round(pos.rvol, 3), "signal_t": pos.sig_t, "entry_t": min_to_hm(pos.entry_m),
                "entry_ref": pos.entry_ref, "entry_px": round(pos.entry_px, 2), "qty": pos.qty,
                "stop0": round(pos.stop0, 2), "target": pos.target, "R": round(pos.R, 2),
                "exit_t": min_to_hm(m), "exit_ref": ref, "exit_px": round(px, 2), "reason": reason,
                "hold_min": m - pos.entry_m, "entry_value": round(ev),
                "gross_pnl": round((ref - pos.entry_ref) * pos.qty, 2),
                "commission": round(pos.buy_comm + comm, 2), "tax": round(tax, 2),
                "slippage": round((pos.entry_px - pos.entry_ref) * pos.qty + (ref - px) * pos.qty, 2),
                "net_pnl": round(net, 2), "gross_ret": (ref / pos.entry_ref - 1), "net_ret": net / ev,
                "r_mult": ((ref - pos.entry_ref) / pos.R) if pos.R > 0 else 0.0,
                "mfe": pos.hi / pos.entry_ref - 1, "mae": pos.lo / pos.entry_ref - 1,
                "size_note": pos.size_note, "after_reach": pos.after_reach, "after_breach": pos.after_breach,
            })
            del positions[pos.symbol]

        for m in sorted(by_min):
            if m >= hm_to_min("15:20"):
                break
            cur = by_min[m]
            here = {syms[k][0].symbol: (k, i) for k, i in cur}
            # 1) 진입 주문
            for s in sorted(orders):
                o = orders[s]
                if s in here:
                    k, i = here[s]
                    b = syms[k][1][i]
                    if m < o.start_m:
                        continue
                    filled_ref = None
                    if o.kind == "market":
                        if m == o.start_m:
                            if b.open <= o.sig.close * o.adapter.market_cap_mult:
                                filled_ref = float(b.open)
                            else:
                                bump("CANCEL_CAP_EXCEEDED")
                        else:
                            bump("CANCEL_NO_NEXT_BAR")
                        if filled_ref is None:
                            del orders[s]
                            cnt.undo_entry(o.adapter.sid, s)
                            continue
                        slip = cfg.costs.slip(o.market)
                    else:
                        if m > o.end_m:
                            bump("CANCEL_LIMIT_EXPIRED")
                            del orders[s]
                            cnt.undo_entry(o.adapter.sid, s)
                            continue
                        if b.low <= o.limit - tick_size(o.limit):
                            filled_ref = float(o.limit)
                        else:
                            continue
                        slip = 0.0
                    del orders[s]
                    a = o.adapter
                    stop = a.stop(o.obj, filled_ref, o.sig)
                    target = a.target(o.obj, filled_ref, o.sig)
                    px = filled_ref * (1 + slip)
                    pos = Pos(a.sid, a, o.obj, s, o.market, o.rvol, o.sig.bar, m, filled_ref, px, o.qty, stop, stop,
                              target, filled_ref - stop, px * o.qty * cfg.costs.commission, o.size_note,
                              reached and not breached, breached)
                    a.filled(o.obj)
                    positions[s] = pos
                    stats["entries"] += 1
                    # 체결 봉 안 손절(보수적: 체결 뒤 저가가 왔다고 가정)
                    pos.hi, pos.lo = max(pos.hi, b.high), min(pos.lo, b.low)
                    if b.low <= pos.stop:
                        close_pos(pos, m, min(float(b.open), pos.stop), "X_STOP", True)
                else:
                    if (o.kind == "market" and m > o.start_m) or (o.kind == "limit" and m > o.end_m):
                        bump("CANCEL_NO_NEXT_BAR" if o.kind == "market" else "CANCEL_LIMIT_EXPIRED")
                        del orders[s]
                        cnt.undo_entry(o.adapter.sid, s)
            # 2) 보유 포지션
            for s in sorted(positions):
                pos = positions[s]
                if s not in here or pos.entry_m == m:
                    continue
                k, i = here[s]
                b = syms[k][1][i]
                pos.hi, pos.lo = max(pos.hi, b.high), min(pos.lo, b.low)
                if pos.exit_from is not None and m >= pos.exit_from:
                    close_pos(pos, m, float(b.open), pos.exit_reason, True)
                elif m >= T_CLOSE_EXIT:
                    close_pos(pos, m, float(b.open), "X_TIME", True)
                elif b.low <= pos.stop:
                    close_pos(pos, m, min(float(b.open), pos.stop), "X_STOP", True)
                elif (rules.exit_allowed("X_TP", m - pos.entry_m)
                      and b.high >= pos.target + tick_size(int(pos.target))):
                    close_pos(pos, m, float(pos.target), "X_TP", False)
                elif not pos.be_done and b.high >= pos.entry_ref + pos.adapter.be_trigger_r * pos.R:
                    pos.be_done = True
                    pos.stop = max(pos.stop, pos.entry_ref * pos.adapter.be_mult)
            # 3) 신호
            sigs = []
            for k, i in sorted(cur):
                p, bl, st, objs = syms[k]
                b = bl[i]
                st.add(b)
                last_close[p.symbol] = b.close
                for ai, (a, obj) in enumerate(objs):
                    sig = a.on_bar(obj, st)
                    pos = positions.get(p.symbol)
                    if pos is not None and pos.strategy == a.sid and pos.exit_from is None:
                        why = a.hold_exit(obj, st)
                        if why:
                            pos.exit_from, pos.exit_reason = m + 1, why
                    if sig is not None:
                        sigs.append((ai, a.rank(sig, p.rvol), a, obj, sig, p, st))
            for s, dd in idx_drop.items():
                if m in dd:
                    idx_last[s] = dd[m]
            # 4) 평가 손익과 일중 규칙
            unreal = 0.0
            for pos in positions.values():
                lc = last_close.get(pos.symbol, pos.entry_ref)
                v = lc * pos.qty
                unreal += v * (1 - cfg.costs.commission - cfg.costs.sell_tax) - (pos.entry_px * pos.qty + pos.buy_comm)
            pnl = (realized + unreal) / day_start
            stats["peak"] = max(stats["peak"], pnl)
            stats["trough"] = min(stats["trough"], pnl)
            if pnl <= -cfg.warn_limit:
                stats["touch3"] = True
            if not cnt.halted and pnl <= -cfg.limits.day_limit:
                cnt.halted = stats["halted"] = True
                for pos in positions.values():
                    if pos.exit_from is None or pos.exit_reason != "X_KILL":
                        pos.exit_from, pos.exit_reason = m + 1, "X_KILL"
                for s, o in list(orders.items()):
                    cnt.undo_entry(o.adapter.sid, s)
                    bump("CANCEL_DAY_HALT")
                orders.clear()
            elif not cnt.soft_stop and pnl <= -cfg.limits.internal_stop:
                cnt.soft_stop = stats["soft"] = True
            if pnl >= cfg.reach and not stats["reach_t"]:
                stats["reach_t"] = min_to_hm(m)
            if cfg.target_rules:
                if not reached and pnl >= cfg.reach:
                    reached = True
                    for pos in positions.values():
                        pos.stop = max(pos.stop, pos.entry_ref * cfg.reach_be_mult)
                if reached:
                    floor = max(cfg.floor_min, stats["peak"] - cfg.floor_gap, floor or 0.0)
                    # 보호선을 '아래로 깨는 순간'에만 전량 청산. 이탈 뒤 새로 든 포지션은 같은 이탈로 다시 청산하지 않음
                    if pnl < floor and above_floor:
                        breached = True
                        stats["breaches"] += 1
                        for pos in positions.values():
                            if pos.exit_from is None:
                                pos.exit_from, pos.exit_reason = m + 1, "X_PROTECT"
                    above_floor = pnl >= floor
            # 5) 신호 → 관문 → 주문
            stats["signals"] += len(sigs)
            res.signals += len(sigs)
            sigs.sort(key=lambda x: (x[0], x[1]))
            for ai, _, a, obj, sig, p, st in sigs:
                s = p.symbol
                if s in positions or s in orders:
                    bump("HELD_OR_PENDING")
                    a.reject(obj, sig)
                    continue
                order_m = m + 1 + cfg.delay_min
                open_total = len(positions) + len(orders)
                open_strat = sum(1 for x in positions.values() if x.strategy == a.sid) + \
                    sum(1 for x in orders.values() if x.adapter.sid == a.sid)
                why = rules.check_entry(cnt, strategy=a.sid, symbol=s, signal_t=sig.bar, order_t=min_to_hm(order_m),
                                        open_total=open_total, open_strategy=open_strat,
                                        strategy_max_per_stock=a.max_per_stock,
                                        max_concurrent_override=1 if breached else None)
                if why is None and idx_drop:
                    if p.market == "K200":
                        keys = [KOSPI_PROXY]
                    elif p.market == "KQ150":
                        keys = [KOSDAQ_PROXY]
                    else:
                        keys = [KOSPI_PROXY, KOSDAQ_PROXY]
                    if any(idx_last.get(x, 0.0) <= cfg.r11_drop for x in keys if x in idx_last):
                        why = "R11_MARKET_DROP"
                if why is None and reached and not breached and p.rvol < cfg.reach_rvol:
                    why = "AFTER5_RVOL_LT_3"
                if why:
                    bump(why)
                    a.reject(obj, sig)
                    continue
                ref = float(sig.close) if a.entry_type == "market" else float(a.entry_limit(obj, sig))
                stop = a.stop(obj, ref, sig)
                risk_cap = cfg.breach_risk if breached else (cfg.reach_risk if reached else cfg.limits.risk_per_trade)
                tail = st.bars[-15:]
                liq = sum(x.val for x in tail) / len(tail) if tail else None
                qty, note = rules.size(equity=equity, slots=cfg.slots, price=ref, risk_per_share=ref - stop,
                                       risk_cap=risk_cap, liquidity_value=liq, liq_frac=cfg.liq_frac)
                if qty <= 0:
                    bump("SIZE_" + note)
                    continue
                if a.entry_type == "market":
                    orders[s] = Order(a, obj, sig, s, p.market, p.rvol, "market", order_m, order_m, None, qty, note, m)
                else:
                    orders[s] = Order(a, obj, sig, s, p.market, p.rvol, "limit", order_m,
                                      order_m + a.limit_valid_min - 1, int(ref), qty, note, m)
                cnt.record_entry(a.sid, s)
        # 장 마감: 15:10 이후 봉이 없어 남은 포지션 → 마지막 봉 종가로 X_EOD (슬리피지 적용)
        for s in sorted(positions):
            pos = positions[s]
            close_pos(pos, hm_to_min("15:15"), float(last_close.get(s, pos.entry_ref)), "X_EOD", True)
        for s, o in orders.items():
            bump("CANCEL_EOD")
        stats.update({"end_equity": equity, "pnl": equity - day_start, "pnl_pct": (equity - day_start) / day_start,
                      "close_ge5": (equity - day_start) / day_start >= cfg.reach})
        stats["peak"] = max(stats["peak"], stats["pnl_pct"])
        stats["trough"] = min(stats["trough"], stats["pnl_pct"])
        res.daily.append(stats)
    res.final_equity = equity
    return res
