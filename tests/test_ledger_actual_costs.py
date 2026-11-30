"""총괄 11/30: ledger_close 실측 비용 확정 + 과거일 재마감(RESOLVED). 숫자는 11/30 대표 PC 실측."""
import json
from datetime import date
from pathlib import Path

import pytest

from stockking.ledger import TRADES_FIELDS, append_csv, apply_actual_costs, reconcile, trade_rows
from stockking.ops import ledger_close
from stockking.ops.paper_report import build_report
from stockking.ops.recovery import RecoveryReport
from stockking.paths import var_root

OPEN = 10_000_000
BROKER_CLOSE = 9_990_863        # 증권사 D+2 예수금
ORDERS = [{"odno": "0000011165", "symbol": "035420", "side": "buy", "filled_qty": 12, "avg_price": 162_791},
          {"odno": "0000014482", "symbol": "035420", "side": "sell", "filled_qty": 12, "avg_price": 162_400}]


def _trades():
    from stockking.ops.ledger_close import PAPER_COSTS
    jidx = {"11165": {"strategy_id": "T_TECH", "reason_code": "T_TECH", "client_order_id": "a"},
            "14482": {"strategy_id": "T_TECH", "reason_code": "T_TECH", "client_order_id": "b"}}
    return trade_rows(date(2026, 11, 30), ORDERS, jidx, PAPER_COSTS, "paper", "KIS-PAPER-01")


def test_estimate_gives_pc_numbers_then_actual_closes_to_zero():
    t = _trades()
    assert [(x["commission"], x["sell_tax"]) for x in t] == [(2_930, 0), (2_923, 3_897)]
    r = reconcile({"cash_d2": OPEN, "qty": {}}, t, {"cash_d2": BROKER_CLOSE, "details": {}, "total_equity": 0})
    assert (r.cash_expected, r.diff_krw) == (9_985_558, 5_305)
    a, why = apply_actual_costs(t, OPEN, BROKER_CLOSE)
    assert a and not why
    assert (a.actual_cost, a.sell_tax, a.actual_commission) == (4_445, 3_897, 548)
    assert a.est_cost == 9_750 and a.fee_estimate_diff == 5_305
    assert sum(x["commission"] for x in a.trades) == 548 and all("실측" in x["note"] for x in a.trades)
    # 회계팀 기준: 건별 원 미만 절사 — 한 요율(≈0.01406%)로 매수 274 + 매도 274 = 548
    assert [x["commission"] for x in a.trades] == [274, 274] and a.rounding == "per_leg_floor"
    assert 0.0001405 < a.observed_rate < 0.0001408 and "건별 원 미만 절사" in a.trades[0]["note"]
    r2 = reconcile({"cash_d2": OPEN, "qty": {}}, a.trades, {"cash_d2": BROKER_CLOSE, "details": {}, "total_equity": 0})
    assert r2.diff_krw == 0 and r2.status == "OK"


def test_unexplained_differences_stay_fail():
    t = _trades()
    a, why = apply_actual_costs(t, OPEN, BROKER_CLOSE - 20_000)      # 비용이 추정보다 훨씬 큼 → 다른 원인
    assert a is None and "범위" in why
    a, why = apply_actual_costs(t, OPEN, BROKER_CLOSE + 10_000)      # 수수료 음수 → 다른 원인
    assert a is None and "범위" in why
    a, why = apply_actual_costs(t, OPEN, BROKER_CLOSE, broker_fees_today=4_000)   # 증권사 제비용과 불일치
    assert a is None and "증권사 당일 제비용" in why
    assert apply_actual_costs(t, OPEN, BROKER_CLOSE, broker_fees_today=4_445)[0] is not None


def _write_1130_files(qty_diffs=None):
    d = ledger_close.ledger_dir("paper", date(2026, 11, 30))
    d.mkdir(parents=True)
    (d / "open_state_20261130.json").write_text(json.dumps({"date": "20261130", "cash_d2": OPEN, "qty": {}}),
                                                encoding="utf-8")
    append_csv(d / "trades.csv", TRADES_FIELDS, _trades())
    (var_root() / "reconcile").mkdir(parents=True)
    (var_root() / "reconcile" / "ledger_20261130.json").write_text(json.dumps(
        {"date": "20261130", "recon_status": "DIFF", "cash_expected": 9_985_558, "cash_broker": BROKER_CLOSE,
         "qty_diffs": qty_diffs or {}, "diff_krw": 5_305}), encoding="utf-8")
    return d


def test_recompute_past_day_resolves_and_report_shows_resolved(monkeypatch):
    d = _write_1130_files()
    monkeypatch.setattr(ledger_close, "make_client", lambda a: pytest.fail("재마감은 증권사에 접속하지 않음"))
    assert ledger_close.main(["--close", "--date", "20261130", "--recompute-actual-costs"]) == 0
    rec = json.loads((var_root() / "reconcile" / "ledger_20261130.json").read_text(encoding="utf-8"))
    assert rec["recon_status"] == "RESOLVED" and rec["diff_krw"] == 0 and rec["original_diff_krw"] == 5_305
    assert rec["fee_estimate_diff"] == 5_305 and rec["actual_cost_krw"] == 4_445 and rec["est_cost_krw"] == 9_750
    assert rec["resolution"].startswith("첫 체결일 수수료 추정 차이 5,305원 → 실측 후 0원")
    assert [(x["side"], x["commission"]) for x in rec["commission_by_trade"]] == [("BUY", 274), ("SELL", 274)]
    assert rec["fee_rounding"] == "per_leg_floor"
    rows = (d / "trades.csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3                                            # 헤더 + 2건 (중복 추가 없이 교체)
    c1 = build_report([], [], RecoveryReport(), [rec], [])[0]
    assert c1[1] == "RESOLVED" and "실측 후 0원" in c1[2]
    assert ledger_close.main(["--close", "--date", "20261130", "--recompute-actual-costs"]) == 0   # 두 번 해도 안전


def test_recompute_keeps_fail_for_qty_difference(monkeypatch):
    _write_1130_files(qty_diffs={"035420": [0, 1]})
    assert ledger_close.main(["--close", "--date", "20261130", "--recompute-actual-costs"]) == 1
    rec = json.loads((var_root() / "reconcile" / "ledger_20261130.json").read_text(encoding="utf-8"))
    assert rec["recon_status"] == "DIFF"
    assert build_report([], [], RecoveryReport(), [rec], [])[0][1] == "FAIL"


def test_normal_close_records_estimate_and_actual(monkeypatch):
    d = ledger_close.ledger_dir("paper", date(2026, 11, 30))
    d.mkdir(parents=True)
    (d / "open_state_20261130.json").write_text(json.dumps({"date": "20261130", "cash_d2": OPEN, "qty": {},
                                                            "equity": {"AUTO": OPEN}}), encoding="utf-8")

    class K:
        def inquire_balance(self):
            return {"cash": BROKER_CLOSE, "cash_d2": BROKER_CLOSE, "total_equity": BROKER_CLOSE, "positions": {},
                    "details": {}, "fees_today": None}

        def inquire_daily_orders(self, ymd):
            return ORDERS
    monkeypatch.setattr(ledger_close, "make_client", lambda a: K())
    monkeypatch.setattr(ledger_close, "load_records", lambda: [
        {"event": "broker_response", "accepted": True, "broker_order_id": o, "client_order_id": c}
        for o, c in (("0000011165", "a"), ("0000014482", "b"))] + [
        {"event": "order_request", "order": {"client_order_id": c, "strategy_id": "T_TECH"}} for c in "ab"])
    assert ledger_close.main(["--close", "--date", "20261130"]) == 0
    rec = json.loads((var_root() / "reconcile" / "ledger_20261130.json").read_text(encoding="utf-8"))
    assert rec["recon_status"] == "OK" and rec["cost_source"] == "actual" and rec["fee_estimate_diff"] == 5_305


def test_per_leg_floor_rate_and_proportional_fallback():
    from stockking.ledger import per_leg_floor_rate
    assert per_leg_floor_rate([100, 100], 1) is None                 # 두 건 같은 금액 → 합계는 짝수만 가능
    assert per_leg_floor_rate([100, 100], 2) is not None
    t = [{"side": "BUY", "gross_amount": 100, "commission": 1, "sell_tax": 0, "qty": 1, "ticker": "A",
          "net_amount": -101, "net_amount_krw": -101, "book": "AUTO", "order_id": "1"},
         {"side": "BUY", "gross_amount": 100, "commission": 1, "sell_tax": 0, "qty": 1, "ticker": "B",
          "net_amount": -101, "net_amount_krw": -101, "book": "AUTO", "order_id": "2"}]
    a, _ = apply_actual_costs(t, 1_000, 1_000 - 200 - 1)             # 실측 수수료 1원 → 건별 절사로 불가
    assert a.rounding == "proportional" and sum(x["commission"] for x in a.trades) == 1
    assert "금액 비례" in a.trades[0]["note"]


def test_recompute_upgrades_old_proportional_split(monkeypatch):
    """11/30 은 PC 가 예전 방식(금액 비례 275/273)으로 재마감해 둠 → 다시 실행하면 건별 절사 274/274, 원래 추정·차이 유지."""
    d = _write_1130_files()
    assert ledger_close.main(["--close", "--date", "20261130", "--recompute-actual-costs"]) == 0
    p = Path("var/reconcile/ledger_20261130.json")
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec.pop("fee_rounding")                                          # 예전 재마감 결과처럼 만듦
    rows = (d / "trades.csv").read_text(encoding="utf-8").replace(",274,0,", ",275,0,").replace(",274,3897,", ",273,3897,")
    assert ",275,0," in rows and ",273,3897," in rows
    (d / "trades.csv").write_text(rows, encoding="utf-8")
    p.write_text(json.dumps(rec), encoding="utf-8")
    assert ledger_close.main(["--close", "--date", "20261130", "--recompute-actual-costs"]) == 0
    rec = json.loads(p.read_text(encoding="utf-8"))
    assert [x["commission"] for x in rec["commission_by_trade"]] == [274, 274]
    assert rec["est_cost_krw"] == 9_750 and rec["fee_estimate_diff"] == 5_305 and rec["original_diff_krw"] == 5_305
    assert rec["resolution"].startswith("첫 체결일 수수료 추정 차이 5,305원 → 실측 후 0원")
