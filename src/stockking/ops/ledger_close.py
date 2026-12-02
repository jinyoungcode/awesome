"""장부 작성·잔고 대사 (D-024 C1). 장 시작 전 스냅샷 → 장 마감 후 장부 작성·대사.

python -m stockking.ops.ledger_close --open            # 08:30 장 시작 전: 증권사 잔고를 시작점으로 저장
python -m stockking.ops.ledger_close --close           # 15:40 장 마감 후: trades/positions/daily_pnl 작성 + 대사
python -m stockking.ops.ledger_close --close --date 20261130 --recompute-actual-costs   # 과거일 재마감(증권사 접속 없음)

수수료·제세금(총괄 11/30): 추정(COST_MODEL v0.2.4)으로 먼저 계산하고, 현금이 안 맞으면 D+2 예수금 변동으로 실제 비용을
역산해 확정한다(ledger.apply_actual_costs). 추정·실측·차이(fee_estimate_diff)를 var/reconcile/ledger_날짜.json 에 남긴다.
수량 차이·범위 밖 차이(원인 불명)는 그대로 DIFF(C1 FAIL).

계좌는 별칭만 기록(기본 KIS-PAPER-01). 계좌번호·키는 장부에 남기지 않는다.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path

from ..paths import var_root
from ..backtest.costs import CostModel
from ..ledger import (DAILY_FIELDS, POSITIONS_FIELDS, TRADES_FIELDS, ActualCosts, append_csv, apply_actual_costs,
                      daily_rows, journal_index, position_rows, read_csv_rows, reconcile, replace_csv_rows, trade_rows)
from .common import Checklist
from .kis_session import add_key_args, make_client
from .tech_orders import load_records

# 회계팀 COST_MODEL v0.2.4 국내 기본(D-045: 현 계좌 영업점 요율 0.147% → 0.15% 보수) — 실측(C-2)으로 확정 예정
PAPER_COSTS = CostModel.kr_v024(slippage_bps=0)


def ledger_dir(mode: str, day: date) -> Path:
    return var_root() / "ledger" / mode / f"{day:%Y}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--open", action="store_true")
    g.add_argument("--close", action="store_true")
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--account", default="KIS-PAPER-01")
    ap.add_argument("--mode", default="paper", choices=["paper"])  # 실전 장부는 T0 승인 후 추가
    ap.add_argument("--recompute-actual-costs", action="store_true",
                    help="--close 와 함께: 저장된 시작점·마감 잔고·trades 로 과거일 비용을 실측 확정(증권사 접속 없음)")
    add_key_args(ap)
    a = ap.parse_args(argv)
    day = datetime.strptime(a.date, "%Y%m%d").date()
    d = ledger_dir(a.mode, day)
    state_path = d / f"open_state_{a.date}.json"
    if a.recompute_actual_costs:
        if not a.close:
            raise ValueError("--recompute-actual-costs 는 --close 와 함께 씁니다")
        return recompute(a.date, day, d, state_path)
    kis = make_client(a)
    bal = kis.inquire_balance()

    if a.open:
        from ..risk.stages import _auto_requested, fix_auto_capital, operating_capital
        if _auto_requested():   # D-046: 1일차 첫 실행 시점의 주문 가능 금액 전액으로 고정
            from .common import fix_capital_logged
            print(f"운용 금액 auto: {fix_capital_logged(bal['cash_d2'] or bal['cash'], command='ledger_close'):,}원")
        state = {"date": a.date, "cash_d2": bal["cash_d2"], "equity": {"AUTO": bal["total_equity"]},
                 "principal": operating_capital(),   # D-046: 장부 원금 = 운용 금액
                 "qty": {s: v["qty"] for s, v in bal["details"].items()}}
        d.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"시작점 저장: {state_path} (D+2 예수금 {bal['cash_d2']:,}원, 보유 {len(state['qty'])}종목)")
        return 0

    if not state_path.exists():
        print(f"시작점 파일이 없습니다: {state_path} — 장 시작 전에 --open 을 먼저 실행하세요")
        return 2
    open_state = json.loads(state_path.read_text(encoding="utf-8"))
    trades = trade_rows(day, kis.inquire_daily_orders(a.date), journal_index(load_records()), PAPER_COSTS,
                        a.mode, a.account)
    manual = {t["ticker"] for t in trades if t["book"] == "MANUAL"}
    positions = position_rows(day, bal, a.mode, a.account, manual)
    recon = reconcile(open_state, trades, bal)
    actual, why = None, ""
    if trades and not recon.qty_diffs:
        fees = bal.get("fees_today")
        actual, why = apply_actual_costs(trades, open_state["cash_d2"], bal["cash_d2"],
                                         broker_fees_today=fees if fees else None)   # 모의가 0 을 주면 교차 확인 생략
        if actual:
            trades = actual.trades
            recon = reconcile(open_state, trades, bal)
    prev_path = d / "last_daily.json"
    prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
    daily = daily_rows(day, a.mode, a.account, open_state, trades, positions, bal, recon, prev)
    append_csv(d / "trades.csv", TRADES_FIELDS, trades)
    append_csv(d / "positions.csv", POSITIONS_FIELDS, positions)
    append_csv(d / "daily_pnl.csv", DAILY_FIELDS, daily)
    prev_path.write_text(json.dumps({r["book"]: r for r in daily}, ensure_ascii=False, default=str), encoding="utf-8")
    (var_root() / "reconcile").mkdir(parents=True, exist_ok=True)
    (var_root() / "reconcile" / f"ledger_{a.date}.json").write_text(json.dumps(
        {"date": a.date, "recon_status": recon.status, "cash_expected": recon.cash_expected,
         "cash_broker": recon.cash_broker, "qty_diffs": recon.qty_diffs, "diff_krw": recon.diff_krw,
         **_cost_fields(actual, why, trades)}, ensure_ascii=False, indent=2), encoding="utf-8")

    cl = Checklist(f"장부·잔고 대사 {a.date}")
    cl.check("현금(D+2 예수금) 1원 단위 일치", recon.diff_krw == 0,
             f"기대 {recon.cash_expected:,} / 증권사 {recon.cash_broker:,} / 차이 {recon.diff_krw:,}원")
    cl.check("보유 수량 일치", not recon.qty_diffs, json.dumps(recon.qty_diffs, ensure_ascii=False))
    cl.check("수동(MANUAL) 체결 없음 — 있으면 별도 집계(D-029)", not manual, f"{sorted(manual)}")
    print(f"장부: {d}/trades.csv ({len(trades)}건), positions.csv ({len(positions)}종목), daily_pnl.csv")
    if actual:
        print(f"  수수료·세금 실측 확정: 추정 {actual.est_cost:,}원 → 실측 {actual.actual_cost:,}원 "
              f"(수수료 {actual.actual_commission:,} + 거래세 {actual.sell_tax:,}), fee_estimate_diff {actual.fee_estimate_diff:,}원")
    elif why and trades:
        print(f"  ※ 실측 확정 불가: {why}")
    return cl.finish()


def _cost_fields(actual: ActualCosts | None, why: str, trades: list[dict]) -> dict:
    if actual:
        return {"cost_source": "actual", "cost_method": actual.method, "est_cost_krw": actual.est_cost,
                "actual_cost_krw": actual.actual_cost, "actual_commission_krw": actual.actual_commission,
                "sell_tax_krw": actual.sell_tax, "fee_estimate_diff": actual.fee_estimate_diff,
                "fee_rounding": actual.rounding, "observed_commission_rate": actual.observed_rate,
                # 회계팀 요청(11/30): 매수·매도 건별 실측 수수료를 따로 기록
                "commission_by_trade": [{"order_id": t["order_id"], "side": t["side"], "gross": t["gross_amount"],
                                         "commission": t["commission"], "sell_tax": t["sell_tax"]}
                                        for t in actual.trades]}
    return {"cost_source": "estimate" if trades else "none", "actual_cost_error": why}


def _has_earlier_fills(path: Path, iso: str) -> bool:
    import csv
    if not path.exists():
        return False
    with path.open(encoding="utf-8", newline="") as fh:
        return any((r.get("trade_date") or "") < iso for r in csv.DictReader(fh))


def recompute(ymd: str, day: date, d: Path, state_path: Path) -> int:
    """과거일 재마감: 저장된 시작점(open_state)·마감 잔고(ledger_날짜.json)·trades.csv 로 비용을 실측 확정.
    성공하면 trades.csv·daily_pnl.csv 의 그날 행을 바꾸고, 대사 결과를 RESOLVED(원래 차이·사유 포함)로 기록."""
    rec_path = var_root() / "reconcile" / f"ledger_{ymd}.json"
    if not state_path.exists() or not rec_path.exists():
        raise RuntimeError(f"재마감 자료 없음: {state_path} / {rec_path} — 그날 --open·--close 기록이 있어야 합니다")
    open_state = json.loads(state_path.read_text(encoding="utf-8"))
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    iso = day.isoformat()
    trades = read_csv_rows(d / "trades.csv", "trade_date", iso)
    for t in trades:
        for k in ("qty", "price", "gross_amount", "commission", "sell_tax", "net_amount", "net_amount_krw"):
            t[k] = int(float(t[k] or 0))
    cl = Checklist(f"장부 재마감(실측 비용) {ymd}")
    if rec.get("recon_status") in ("OK", "RESOLVED") and rec.get("cost_source") == "actual" \
            and rec.get("fee_rounding") == "per_leg_floor":   # 예전(금액 비례) 재마감분은 건별 절사로 다시 계산
        cl.check("이미 실측 확정됨", True, rec.get("resolution", ""))
        return cl.finish()
    if rec.get("qty_diffs"):
        cl.check("보유 수량 일치", False, f"수량 차이 {rec['qty_diffs']} — 비용으로 해결할 수 없음(C1 FAIL 유지)")
        return cl.finish()
    actual, why = apply_actual_costs(trades, open_state["cash_d2"], rec["cash_broker"])
    if actual and rec.get("est_cost_krw") is not None:   # 이미 실측으로 바뀐 trades 를 다시 계산할 때도 원래 추정값 유지
        from dataclasses import replace as _replace
        actual = _replace(actual, est_cost=int(rec["est_cost_krw"]))
    if not actual:
        cl.check("실측 비용으로 현금 차이 설명", False, why or "체결 없음")
        return cl.finish()
    closing = {"cash_d2": rec["cash_broker"], "details": {}, "total_equity": 0}
    expected = reconcile({**open_state, "qty": {}}, actual.trades, closing).cash_expected
    diff_after = rec["cash_broker"] - expected
    replace_csv_rows(d / "trades.csv", TRADES_FIELDS, "trade_date", iso, actual.trades)
    daily = read_csv_rows(d / "daily_pnl.csv", "date", iso)
    for r in daily:
        if r.get("book") == "AUTO":
            r.update({"commission_krw": sum(t["commission"] for t in actual.trades if t["book"] == "AUTO"),
                      "recon_diff_krw": diff_after, "recon_status": "RESOLVED" if diff_after == 0 else "DIFF",
                      "note": (r.get("note", "") + " 수수료 실측 재마감").strip()})
    if daily:
        replace_csv_rows(d / "daily_pnl.csv", DAILY_FIELDS, "date", iso, daily)
    first_fill = not _has_earlier_fills(d / "trades.csv", iso)
    original_diff = rec.get("original_diff_krw", rec.get("diff_krw", 0))
    resolution = (f"{'첫 체결일 ' if first_fill else ''}수수료 추정 차이 {original_diff:,}원 → "
                  f"실측 후 {diff_after:,}원 (fee_estimate_diff {actual.fee_estimate_diff:,}원)")
    rec.update({"recon_status": "RESOLVED" if diff_after == 0 else "DIFF", "original_diff_krw": original_diff,
                "diff_krw": diff_after, "cash_expected": expected, "resolution": resolution,
                "recomputed_at": datetime.now().isoformat(timespec="seconds"),
                **_cost_fields(actual, "", actual.trades)})
    rec_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    cl.check("실측 비용 반영 후 현금 1원 단위 일치", diff_after == 0, resolution)
    return cl.finish()


if __name__ == "__main__":
    from .common import run_cli
    raise SystemExit(run_cli(main))
