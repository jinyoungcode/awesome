"""분봉 백테스트 지표 — 거래·일별 결과 → 요약 (EVALUATION §3.5·§3.6, DAYTRADING_BACKTEST_JUDGMENT ①)."""

from __future__ import annotations

import math
import statistics as stx

TRADING_DAYS_PER_YEAR = 250


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q
    f = math.floor(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def sharpe(daily_ret: list[float]) -> float | None:
    if len(daily_ret) < 2:
        return None
    sd = stx.pstdev(daily_ret)
    return None if sd == 0 else stx.fmean(daily_ret) / sd * math.sqrt(TRADING_DAYS_PER_YEAR)


def max_drawdown(daily: list[dict], start_equity: float) -> tuple[float, str, str]:
    peak, peak_d = start_equity, daily[0]["date"] if daily else ""
    mdd, a, b = 0.0, "", ""
    for r in daily:
        e = r["end_equity"]
        if e > peak:
            peak, peak_d = e, r["date"]
        dd = e / peak - 1
        if dd < mdd:
            mdd, a, b = dd, peak_d, r["date"]
    return mdd, a, b


def trade_stats(trades: list[dict]) -> dict:
    n = len(trades)
    if not n:
        return {"trades": 0}
    nets = [t["net_pnl"] for t in trades]
    win = [x for x in nets if x > 0]
    loss = [x for x in nets if x <= 0]
    cost_ret = [(t["commission"] + t["tax"] + t["slippage"]) / t["entry_value"] for t in trades]
    gross_ret = [t["gross_pnl"] / t["entry_value"] for t in trades]
    avg_win = stx.fmean([t["net_ret"] for t in trades if t["net_pnl"] > 0]) if win else 0.0
    avg_loss = stx.fmean([t["net_ret"] for t in trades if t["net_pnl"] <= 0]) if loss else 0.0
    reasons: dict = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {
        "trades": n,
        "win_rate": len(win) / n,
        "avg_net_ret": stx.fmean(t["net_ret"] for t in trades),
        "median_net_ret": stx.median(t["net_ret"] for t in trades),
        "avg_gross_ret": stx.fmean(gross_ret),
        "avg_cost_ret": stx.fmean(cost_ret),
        "cost_multiple": (stx.fmean(gross_ret) / stx.fmean(cost_ret)) if stx.fmean(cost_ret) > 0 else None,
        "payoff": (avg_win / -avg_loss) if avg_loss < 0 else None,
        "pf": (sum(win) / -sum(loss)) if sum(loss) < 0 else (math.inf if win else None),
        "net_pnl": sum(nets),
        "gross_pnl": sum(t["gross_pnl"] for t in trades),
        "commission": sum(t["commission"] for t in trades),
        "tax": sum(t["tax"] for t in trades),
        "slippage": sum(t["slippage"] for t in trades),
        "avg_hold_min": stx.fmean(t["hold_min"] for t in trades),
        "avg_r": stx.fmean(t["r_mult"] for t in trades),
        "exit_reasons": reasons,
        "max_symbol_roundtrips": max(_count_by(trades, ("date", "symbol")).values()),
    }


def _count_by(trades, keys) -> dict:
    out: dict = {}
    for t in trades:
        k = tuple(t[x] for x in keys)
        out[k] = out.get(k, 0) + 1
    return out


def target_stats(daily: list[dict], ts: dict, reach: float = 0.05, slot_weight: float = 0.20) -> dict:
    """D-055 목표 지표 T1~T7 (EVALUATION §3.6)."""
    n = len(daily)
    if not n:
        return {}
    hit = [r for r in daily if r["reach_t"]]
    no = [r for r in daily if not r["reach_t"]]
    buckets: dict = {}
    for r in hit:
        h, m = int(r["reach_t"][:2]), int(r["reach_t"][3:5])
        b = f"{h:02d}:{0 if m < 30 else 30:02d}"
        buckets[b] = buckets.get(b, 0) + 1
    after = [r["pnl_pct"] - reach for r in hit]
    give = [r["peak"] - r["pnl_pct"] for r in hit]
    closes_no = [r["pnl_pct"] for r in no]
    tpd = (ts.get("trades", 0) / n) if n else 0
    t7 = (ts.get("avg_net_ret", 0.0) * tpd * slot_weight) / reach if ts.get("trades") else 0.0
    return {
        "T1_reach_days": len(hit), "T1_reach_ratio": len(hit) / n,
        "T2_close_days": sum(1 for r in daily if r["close_ge5"]),
        "T2_close_ratio": sum(1 for r in daily if r["close_ge5"]) / n,
        "T3_reach_time": dict(sorted(buckets.items())),
        "T4_after_mean": stx.fmean(after) if after else None,
        "T4_after_median": stx.median(after) if after else None,
        "T4_after_max": max(after) if after else None,
        "T5_giveback_mean": stx.fmean(give) if give else None,
        "T5_giveback_max": max(give) if give else None,
        "T5_closed_below5": sum(1 for r in hit if r["pnl_pct"] < reach),
        "T6_p05": _pct(closes_no, 0.05), "T6_median": _pct(closes_no, 0.5), "T6_p95": _pct(closes_no, 0.95),
        "T6_touch3_days": sum(1 for r in daily if r["touch3"]),
        "T6_halt_days": sum(1 for r in daily if r["halted"]),
        "T7_ratio": t7,
    }


def summarize(trades: list[dict], daily: list[dict], start_equity: float) -> dict:
    ts = trade_stats(trades)
    n = len(daily)
    rets = [r["pnl_pct"] for r in daily]
    mdd, a, b = max_drawdown(daily, start_equity) if daily else (0.0, "", "")
    end = daily[-1]["end_equity"] if daily else start_equity
    out = {
        **ts,
        "days": n,
        "trade_days": sum(1 for r in daily if r["entries"]),
        "trades_per_day": ts.get("trades", 0) / n if n else 0,
        "start_equity": start_equity, "end_equity": end, "total_ret": end / start_equity - 1,
        "sharpe": sharpe(rets),
        "mdd": mdd, "mdd_from": a, "mdd_to": b,
        "touch3_days": sum(1 for r in daily if r["touch3"]),
        "touch3_per_year": (sum(1 for r in daily if r["touch3"]) * TRADING_DAYS_PER_YEAR / n) if n else 0,
        "halt_days": sum(1 for r in daily if r["halted"]),
        "soft_stop_days": sum(1 for r in daily if r["soft"]),
        "best_day": max(rets) if rets else None, "worst_day": min(rets) if rets else None,
        "daily_p05": _pct(rets, 0.05), "daily_median": _pct(rets, 0.5), "daily_p95": _pct(rets, 0.95),
    }
    out.update(target_stats(daily, ts))
    top5 = sorted((r["pnl"] for r in daily), reverse=True)[:5]
    out["net_ex_top5"] = sum(r["pnl"] for r in daily) - sum(top5)
    return out


def monthly(daily: list[dict]) -> list[dict]:
    out: dict = {}
    for r in daily:
        k = r["date"][:7]
        o = out.setdefault(k, {"month": k, "pnl": 0.0, "days": 0, "entries": 0, "start": r["start_equity"]})
        o["pnl"] += r["pnl"]
        o["days"] += 1
        o["entries"] += r["entries"]
    for o in out.values():
        o["ret"] = o["pnl"] / o["start"]
    return [out[k] for k in sorted(out)]


def daily_histogram(daily: list[dict], edges=(-0.05, -0.03, -0.02, -0.01, -0.005, 0.0, 0.005, 0.01, 0.02, 0.03, 0.05)) -> list[tuple[str, int]]:
    rets = [r["pnl_pct"] for r in daily if r["entries"]]
    labels, counts = [], []
    lo = None
    for e in list(edges) + [None]:
        if lo is None:
            lab = f"< {e:+.1%}"
            c = sum(1 for x in rets if x < e)
        elif e is None:
            lab = f"≥ {lo:+.1%}"
            c = sum(1 for x in rets if x >= lo)
        else:
            lab = f"{lo:+.1%} ~ {e:+.1%}"
            c = sum(1 for x in rets if lo <= x < e)
        labels.append(lab)
        counts.append(c)
        lo = e
    return list(zip(labels, counts))
