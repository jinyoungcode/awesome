"""전략 1개(또는 합산) 백테스트 전체 실행 — 판정표 ①(DAYTRADING_BACKTEST_JUDGMENT) 순서 그대로.

1. IS 27조합(기본 비용) → 2. 고원 중심 선택(IS 거래당 순수익, 이웃 평균) → 3. 선택 조합으로 OOS 1회·전체 기간
4. 스트레스(슬리피지 2배·1분 지연·비용 2배·최고 5일 제외)와 보조 비용(D_COMMON 0.10/0.20)·15만 원 계좌
5. 무작위 진입 1,000회 → 6. J1~J12 판정 → trial_log.csv 와 리포트
"""

from __future__ import annotations

import csv
import json
import pickle
import random
import statistics as stx
import subprocess
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from .adapters import get_adapter
from .data import KOSPI_PROXY, Prepared
from .metrics import monthly, sharpe, summarize
from .sim import COSTS_DCOMMON, SimConfig, simulate


@dataclass(frozen=True)
class Periods:
    warmup_end: str = "2025-12-31"
    is_start: str = "2026-01-02"
    is_end: str = "2026-08-31"
    oos_start: str = "2026-09-01"
    oos_end: str = "2026-12-01"

    def days(self, all_days: list[str], which: str) -> list[str]:
        if which == "IS":
            return [d for d in all_days if self.is_start <= d <= self.is_end]
        if which == "OOS":
            return [d for d in all_days if self.oos_start <= d <= self.oos_end]
        return [d for d in all_days if self.is_start <= d <= self.oos_end]


# ---------------------------------------------------------------- 병렬 실행
_PREP: Prepared | None = None


def _init_worker(cache_path: str) -> None:
    global _PREP
    with open(cache_path, "rb") as fh:
        _PREP = pickle.load(fh)


def _task(args):
    sids, params, days, cfg = args
    adapters = [get_adapter(s)(params.get(s)) for s in sids]
    r = simulate(_PREP, adapters, days, cfg)
    return r.trades, r.daily, r.rejects, r.signals


class Executor:
    def __init__(self, prep: Prepared, workers: int, cache_path: str | None) -> None:
        self.prep = prep
        self.pool = None
        if workers > 1 and cache_path and Path(cache_path).exists():
            self.pool = ProcessPoolExecutor(max_workers=workers, initializer=_init_worker, initargs=(cache_path,))

    def map(self, tasks: list[tuple]) -> list[tuple]:
        global _PREP
        if self.pool:
            return list(self.pool.map(_task, tasks))
        _PREP = self.prep
        return [_task(t) for t in tasks]

    def close(self):
        if self.pool:
            self.pool.shutdown()


# ---------------------------------------------------------------- 고원 선택 (판정표 §1.4)
def neighbors(grid: dict, combo: dict) -> list[dict]:
    out = []
    for k, vals in grid.items():
        i = vals.index(combo[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                out.append({**combo, k: vals[j]})
    return out


def plateau_select(grid: dict, rows: list[dict]) -> tuple[dict, list[dict]]:
    key = lambda c: tuple(c[k] for k in grid)  # noqa: E731
    val = {key(r["params"]): (r["stats"].get("avg_net_ret") if r["stats"].get("trades") else None) for r in rows}
    scored = []
    for r in rows:
        nb = neighbors(grid, r["params"])
        vs = [val[key(r["params"])]] + [val[key(n)] for n in nb]
        vs0 = [v if v is not None else 0.0 for v in vs]   # 거래 0건 조합은 0 으로 봄
        nb_pos = sum(1 for n in nb if (val[key(n)] or 0) > 0)
        scored.append({**r, "nb_mean": stx.fmean(vs0), "nb_n": len(nb), "nb_pos": nb_pos,
                       "plateau_ok": nb_pos * 2 >= len(nb)})
    best = max(scored, key=lambda r: (r["nb_mean"], -sum(1 for _ in r["params"])))
    return best, scored


# ---------------------------------------------------------------- 국면 구분
def regime_peak(prep: Prepared, days: list[str], override: str | None) -> tuple[str, str]:
    if override:
        return override, "지정값(--regime-peak)"
    px = [(d, prep.closes[d].get(KOSPI_PROXY)) for d in days]
    px = [(d, c) for d, c in px if c]
    if len(px) > len(days) * 0.8:
        return max(px, key=lambda x: x[1])[0], "KODEX 200(069500) 종가 최고일"
    members = [s for s, m in prep.markets.items() if m == "K200"] or None
    lvl, idx = 1.0, []
    prev = None
    for d in days:
        c = prep.closes[d]
        if prev:
            rs = [c[s] / prev[s] - 1 for s in (members or c) if s in c and s in prev and prev[s] > 0]
            if rs:
                lvl *= 1 + stx.fmean(rs)
        idx.append((d, lvl))
        prev = c
    return max(idx, key=lambda x: x[1])[0], "대용 지수(KOSPI200 구성종목 동일가중) 최고일 — 자료팀 regime 데이터 오면 교체"


# ---------------------------------------------------------------- 무작위 진입 벤치마크
def random_benchmark(prep: Prepared, daily: list[dict], days: list[str], cfg: SimConfig, runs: int, seed: int) -> dict:
    """같은 날 같은 관심 목록에서 전략 진입 수(최대 3)만큼 무작위 종목을 09:30 에 사서 15:10 에 판다(D01 §9, EVALUATION §3.4).
    1회 = 날짜별 일수익(슬롯 20% × 거래 순수익률 합) → 누적 수익·샤프. 실제 전략과 같은 기준으로 비교."""
    rng = random.Random(seed)
    n_by_day = {r["date"]: min(3, r["entries"]) for r in daily}
    pool: dict[str, list[float]] = {}
    for d in days:
        if not n_by_day.get(d):
            continue
        rets = []
        for p in prep.picks.get(d, []):
            bl = prep.bars.get(d, {}).get(p.symbol)
            if not bl:
                continue
            buy = next((b for b in bl if "09:30" <= b[0] <= "09:35"), None)
            sell = next((b for b in bl if b[0] >= "15:10"), None) or bl[-1]
            if not buy:
                continue
            sl = cfg.costs.slip(p.market)
            bp = buy[1] * (1 + sl)
            sp = (sell[1] if sell[0] >= "15:10" else sell[4]) * (1 - sl)
            rets.append(sp * (1 - cfg.costs.commission - cfg.costs.sell_tax) / (bp * (1 + cfg.costs.commission)) - 1)
        pool[d] = rets
    w = 1.0 / cfg.slots
    tot, shp = [], []
    for _ in range(runs):
        dr = []
        for d in days:
            k = n_by_day.get(d, 0)
            rs = pool.get(d, [])
            if k and rs:
                dr.append(w * sum(rng.sample(rs, min(k, len(rs)))))
            else:
                dr.append(0.0)
        tot.append(sum(dr))
        shp.append(sharpe(dr) or 0.0)
    strat_tot = sum(r["pnl_pct"] for r in daily)
    strat_shp = sharpe([r["pnl_pct"] for r in daily]) or 0.0
    return {
        "runs": runs, "seed": seed,
        "strategy_sum_ret": strat_tot, "strategy_sharpe": strat_shp,
        "rand_sum_ret_p50": stx.median(tot) if tot else None, "rand_sum_ret_p95": sorted(tot)[int(0.95 * (len(tot) - 1))] if tot else None,
        "rand_sharpe_p50": stx.median(shp) if shp else None, "rand_sharpe_p95": sorted(shp)[int(0.95 * (len(shp) - 1))] if shp else None,
        # 전략 이상인 무작위 비율 = 상위 몇 % (작을수록 좋음)
        "top_pct_sharpe": sum(1 for x in shp if x >= strat_shp) / len(shp) if shp else None,
        "top_pct_sum_ret": sum(1 for x in tot if x >= strat_tot) / len(tot) if tot else None,
    }


# ---------------------------------------------------------------- 판정 (판정표 §1.5)
def judge(st: dict) -> list[dict]:
    """st: is, oos, full, delay, slip2, bench, up, down, plateau_ok → [{id, name, value, verdict}]"""
    A, H, X = "채택", "보류", "폐기"
    out = []

    def add(i, name, value, verdict, note=""):
        out.append({"id": i, "name": name, "value": value, "verdict": verdict, "note": note})

    oos, full = st["oos"], st["full"]
    v = oos.get("avg_net_ret") if oos.get("trades") else None
    add("J1", "OOS 거래당 순수익", v, A if (v or 0) > 0 else X, "OOS 거래 0건" if v is None else "")
    cm = full.get("cost_multiple")
    add("J2", "비용 배수(전체)", cm, A if cm is not None and cm >= 2 else (X if cm is None or cm < 1.0 else H))
    ni, no = st["is"].get("trades", 0), oos.get("trades", 0)
    add("J3", "거래 수 IS/OOS", f"{ni}/{no}", A if ni >= 150 and no >= 50 else (X if ni < 80 else H))
    mdd = full.get("mdd", 0.0)
    add("J4", "최대 낙폭(전체)", mdd, A if mdd >= -0.15 else (H if mdd >= -0.25 else X))
    s = oos.get("sharpe")
    add("J5", "OOS 샤프", s, A if s is not None and s >= 1.0 else (X if s is None or s < 0 else H))
    dn = st["delay"].get("net_pnl", 0.0)
    add("J6", "1분 지연 순손익(전체)", dn, A if dn > 0 else H)
    pf = st["slip2"].get("pf")
    add("J7", "슬리피지 2배 PF(전체)", pf, A if pf is not None and pf >= 1.1 else (H if pf is not None and pf >= 1.0 else X))
    t3 = full.get("touch3_per_year", 0)
    add("J8", "−3% 도달(연환산)", t3, A if t3 <= 5 else (H if t3 <= 10 else X))
    up, dw = st["up"].get("avg_net_ret"), st["down"].get("avg_net_ret")
    k = sum(1 for x in (up, dw) if x is not None and x > 0)
    add("J9", "상승/하락 구간 거래당 순수익", f"{_p(up)} / {_p(dw)}", A if k == 2 else (H if k == 1 else X))
    tp = st["bench"].get("top_pct_sharpe")
    add("J10", "무작위 진입 대비(샤프 상위 %)", tp, A if tp is not None and tp <= 0.05 else (H if tp is not None and tp <= 0.20 else X))
    ex = full.get("net_ex_top5", 0.0)
    add("J11", "최고 5일 제외 순손익(전체)", ex, A if ex > 0 else H)
    flag = (s is not None and s > 3) or ((oos.get("win_rate") or 0) > 0.7 and (oos.get("payoff") or 0) > 2)
    add("J12", "현실성 검사(OOS)", "플래그" if flag else "없음", X if flag else A,
        "버그 의심 — 원인 확인 전 채택 금지" if flag else "")
    if not st.get("plateau_ok", True):
        add("P", "고원 선택(§1.4)", "고원 없음", X, "선택 조합 이웃의 절반 이상이 순수익 ≤ 0")
    return out


def overall(rows: list[dict]) -> str:
    vs = [r["verdict"] for r in rows]
    return "폐기" if "폐기" in vs else ("채택" if all(v == "채택" for v in vs) else "보류")


def _p(x) -> str:
    return "—" if x is None else f"{x:+.2%}"


# ---------------------------------------------------------------- 기록
TRIAL_FIELDS = ["run_at", "run_id", "strategy", "params", "phase", "cost", "period", "days", "trades", "win_rate",
                "avg_net_ret", "avg_gross_ret", "pf", "net_pnl", "total_ret", "sharpe", "mdd", "data_hash", "commit",
                "note"]


def git_commit() -> str:
    try:
        here = Path(__file__).resolve().parents[4]
        r = subprocess.run(["git", "-C", str(here), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           timeout=10)
        dirty = subprocess.run(["git", "-C", str(here), "status", "--porcelain", "--", "src"], capture_output=True,
                               text=True, timeout=10).stdout.strip()
        return (r.stdout.strip() or "unknown") + ("+dirty" if dirty else "")
    except Exception:  # noqa: BLE001
        return "unknown"


def append_trials(path: Path, rows: list[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=TRIAL_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)
    with path.open(encoding="utf-8-sig") as fh:
        return sum(1 for _ in fh) - 1


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys = list(rows[0].keys())
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- 메인
def run(prep: Prepared, sids: list[str], out_root: Path, *, periods: Periods = Periods(), workers: int = 1,
        bench_runs: int = 1000, seed: int = 20261208, regime_override: str | None = None,
        fixed_params: dict | None = None, trial_log: Path | None = None, log=print) -> dict:
    t0 = datetime.now()
    tag = "+".join(sids)
    run_id = f"{tag}_{t0:%Y%m%d_%H%M%S}"
    out = Path(out_root) / run_id
    out.mkdir(parents=True, exist_ok=True)
    commit = git_commit()
    days_is, days_oos, days_full = (periods.days(prep.days, w) for w in ("IS", "OOS", "FULL"))
    if not days_is:
        raise SystemExit(f"IS 구간({periods.is_start}~{periods.is_end})에 데이터가 없습니다. 적재 기간: "
                         f"{prep.days[0]}~{prep.days[-1]}")
    base = SimConfig()
    ex = Executor(prep, workers, prep.__dict__.get("cache_path"))
    trials: list[dict] = []

    def trial(params, phase, cfg, period, days, stats, note=""):
        trials.append({"run_at": f"{t0:%Y-%m-%d %H:%M:%S}", "run_id": run_id, "strategy": tag,
                       "params": json.dumps(params, ensure_ascii=False, sort_keys=True), "phase": phase,
                       "cost": cfg.costs.label + (f" delay{cfg.delay_min}" if cfg.delay_min else "")
                       + (f" capital{int(cfg.capital)}" if cfg.capital != 10_000_000 else "")
                       + (" V4" if cfg.universe == "v4" else ""),
                       "period": period, "days": len(days), "trades": stats.get("trades", 0),
                       "win_rate": _r(stats.get("win_rate")), "avg_net_ret": _r(stats.get("avg_net_ret")),
                       "avg_gross_ret": _r(stats.get("avg_gross_ret")), "pf": _r(stats.get("pf")),
                       "net_pnl": round(stats.get("net_pnl", 0.0)), "total_ret": _r(stats.get("total_ret")),
                       "sharpe": _r(stats.get("sharpe")), "mdd": _r(stats.get("mdd")), "data_hash": prep.data_hash,
                       "commit": commit, "note": note})

    # 1~2. IS 그리드 + 고원 선택 (전략 1개일 때만; 합산은 각 전략 확정 조합을 받는다)
    grid_rows: list[dict] = []
    if len(sids) == 1 and not fixed_params:
        A = get_adapter(sids[0])
        combos = A.combos()
        log(f"[1] IS {len(combos)}조합 ({days_is[0]}~{days_is[-1]}, {len(days_is)}일) …")
        res = ex.map([(sids, {sids[0]: c}, days_is, base) for c in combos])
        for c, (tr, dl, rj, ns) in zip(combos, res):
            stt = summarize(tr, dl, base.capital)
            grid_rows.append({"params": c, "stats": stt})
            trial(c, "IS_GRID", base, "IS", days_is, stt)
        best, scored = plateau_select(A.grid, grid_rows)
        grid_rows = scored
        chosen = {sids[0]: best["params"]}
        plateau_ok = best["plateau_ok"]
        log(f"[2] 고원 중심: {best['params']} (이웃 평균 {best['nb_mean']:+.3%}, 이웃 양수 {best['nb_pos']}/{best['nb_n']})")
    else:
        chosen = fixed_params or {s: get_adapter(s).default for s in sids}
        plateau_ok = True
        log(f"[1~2] 조합 고정: {chosen}")

    # 3~4. 선택 조합 실행 묶음
    variants = {
        "base": base,
        "slip2": replace(base, costs=base.costs.scaled(slip_mult=2, label="D-063 슬리피지 2배"), label="slip2"),
        "delay": replace(base, delay_min=1, label="delay1"),
        "cost2": replace(base, costs=base.costs.scaled(slip_mult=2, fee_mult=2, label="D-063 비용 2배"), label="cost2"),
        "aux": replace(base, costs=COSTS_DCOMMON, label="aux"),
        "aux_slip2": replace(base, costs=COSTS_DCOMMON.scaled(slip_mult=2, label="D_COMMON 슬리피지 2배"), label="aux_slip2"),
        "aux_delay": replace(base, costs=COSTS_DCOMMON, delay_min=1, label="aux_delay"),
        "small": replace(base, capital=150_000, label="small150k"),
        "small_aux": replace(base, capital=150_000, costs=COSTS_DCOMMON, label="small150k_aux"),
        "v4": replace(base, universe="v4", label="V4 축소 유니버스"),
    }
    jobs = []
    for name, cfg in variants.items():
        jobs.append((name, "FULL", days_full, cfg))
    for name in ("base", "aux", "v4"):
        jobs.append((name, "OOS", days_oos, variants[name]))
        jobs.append((name, "IS", days_is, variants[name]))
    log(f"[3~4] 선택 조합 OOS·전체·스트레스 {len(jobs)}회 …")
    res = ex.map([(sids, chosen, d, c) for _, _, d, c in jobs])
    ex.close()
    R: dict = {}
    for (name, per, days, cfg), (tr, dl, rj, ns) in zip(jobs, res):
        stt = summarize(tr, dl, cfg.capital)
        stt["rejects"], stt["signals"] = rj, ns
        R[(name, per)] = {"trades": tr, "daily": dl, "stats": stt, "cfg": cfg}
        trial(chosen, "SELECTED" if per != "OOS" else "OOS_ONCE", cfg, per, days, stt,
              note="OOS 1회 개봉" if per == "OOS" else "")

    peak, peak_src = regime_peak(prep, days_full, regime_override)

    def split(name):
        full = R[(name, "FULL")]
        up_t = [t for t in full["trades"] if t["date"] <= peak]
        dn_t = [t for t in full["trades"] if t["date"] > peak]
        up_d = [r for r in full["daily"] if r["date"] <= peak]
        dn_d = [r for r in full["daily"] if r["date"] > peak]
        cap = full["cfg"].capital
        return (summarize(up_t, up_d, up_d[0]["start_equity"] if up_d else cap),
                summarize(dn_t, dn_d, dn_d[0]["start_equity"] if dn_d else cap))

    log(f"[5] 무작위 진입 {bench_runs}회 …")
    bench = random_benchmark(prep, R[("base", "FULL")]["daily"], days_full, base, bench_runs, seed)
    bench_aux = random_benchmark(prep, R[("aux", "FULL")]["daily"], days_full, variants["aux"], bench_runs, seed)

    judgments = {}
    for col, (b, s2, dl, bn) in {"base": ("base", "slip2", "delay", bench),
                                  "aux": ("aux", "aux_slip2", "aux_delay", bench_aux)}.items():
        up, dn = split(b)
        rows = judge({"is": R[(b, "IS")]["stats"], "oos": R[(b, "OOS")]["stats"], "full": R[(b, "FULL")]["stats"],
                      "delay": R[(dl, "FULL")]["stats"], "slip2": R[(s2, "FULL")]["stats"], "bench": bn,
                      "up": up, "down": dn, "plateau_ok": plateau_ok})
        judgments[col] = {"rows": rows, "overall": overall(rows), "up": up, "down": dn}

    total_trials = append_trials(trial_log or (Path(out_root) / "trial_log.csv"), trials)

    # 산출 파일
    write_csv(out / "trades_full_base.csv", R[("base", "FULL")]["trades"])
    write_csv(out / "trades_full_aux.csv", R[("aux", "FULL")]["trades"])
    write_csv(out / "daily_full_base.csv", [{k: v for k, v in r.items()} for r in R[("base", "FULL")]["daily"]])
    write_csv(out / "monthly_full_base.csv", monthly(R[("base", "FULL")]["daily"]))
    if grid_rows:
        write_csv(out / "grid_is.csv", [{**r["params"], **{k: r["stats"].get(k) for k in
                  ("trades", "win_rate", "avg_net_ret", "pf", "sharpe", "mdd", "net_pnl")},
                  "nb_mean": r["nb_mean"], "nb_pos": r["nb_pos"], "nb_n": r["nb_n"]} for r in grid_rows])
    meta = {
        "run_id": run_id, "strategies": sids, "chosen": chosen, "plateau_ok": plateau_ok, "commit": commit,
        "data_root": prep.data_root, "data_hash": prep.data_hash, "data_days": [prep.days[0], prep.days[-1], len(prep.days)],
        "n_symbols": prep.n_symbols, "periods": asdict(periods), "regime_peak": peak, "regime_source": peak_src,
        "warnings": prep.warnings, "selection_excluded": prep.excl,
        "avg_picks_per_day": stx.fmean(len(prep.picks[d]) for d in days_full) if days_full else 0,
        "bench": bench, "bench_aux": bench_aux, "total_trials": total_trials,
        "elapsed_sec": None, "base_costs": asdict(base.costs), "aux_costs": asdict(COSTS_DCOMMON),
    }
    meta["elapsed_sec"] = round((datetime.now() - t0).total_seconds(), 1)
    stats_out = {f"{n}|{p}": v["stats"] for (n, p), v in R.items()}
    (out / "summary.json").write_text(json.dumps({"meta": meta, "stats": stats_out, "judgments": judgments,
                                                  "grid": [{"params": r["params"], "nb_mean": r["nb_mean"],
                                                            **{k: r["stats"].get(k) for k in ("trades", "avg_net_ret", "sharpe")}}
                                                           for r in grid_rows]},
                                                 ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    from .report import write_reports
    write_reports(out, meta, R, judgments, grid_rows)
    log(f"[완료] {out}  ({meta['elapsed_sec']}초, 누적 시행 {total_trials}회)")
    return {"out": out, "meta": meta, "R": R, "judgments": judgments, "grid": grid_rows}


def _r(x, n=6):
    return None if x is None else (round(x, n) if isinstance(x, float) else x)

