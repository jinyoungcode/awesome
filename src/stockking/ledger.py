"""회계팀 장부 양식 v0.2 자동 작성 + 장부·잔고 대사 (D-024 C1).

근거: teams/05-finance/ledger/README.md v0.2 (claude/stock-king-05-finance 브랜치)
- trades.csv / positions.csv / daily_pnl.csv 를 같은 필드명으로 작성. 런타임 산출물은
  var/ledger/<mode>/<YYYY>/ (gitignore) — 회계팀 검증 후 회계팀이 teams/05-finance/ledger/ 로 옮긴다.
- book: 감사 로그의 증권사 접수 주문번호와 매칭되면 AUTO, 아니면 MANUAL (D-029)
- 리스크 한도용 수치는 AUTO 만 사용
- 국내 주식만 (미국·환율 필드는 PR #2 병합 후 채움: 지금은 currency=KRW, fx_rate=1)

대사 방식 (system book vs broker)
- 장 시작 전 스냅샷(open_state.json): 증권사 잔고(D+2 예수금·보유수량)를 시스템 장부의 시작점으로 저장
- 장 마감 후: 시작점 + 당일 체결(수수료·세금 포함 net) = 시스템 기대 현금·수량
  → 증권사 마감 잔고와 1원·1주 단위 비교. 하나라도 다르면 recon_status=DIFF
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .backtest.costs import CostModel

TRADES_FIELDS = ["trade_id", "trade_date", "settle_date", "account", "mode", "book", "market", "currency", "ticker",
                 "name", "side", "qty", "price", "gross_amount", "commission", "sell_tax", "sec_fee", "finra_taf",
                 "other_fee", "net_amount", "fx_rate", "net_amount_krw", "order_id", "strategy_id", "reason_code",
                 "note"]
POSITIONS_FIELDS = ["date", "account", "mode", "book", "ticker", "name", "market", "currency", "qty", "avg_cost",
                    "close_price", "market_value", "fx_rate", "market_value_krw", "unrealized_pnl_krw", "weight"]
DAILY_FIELDS = ["date", "account", "mode", "book", "start_equity_krw", "cash_flow_krw", "end_equity_krw", "krw_cash",
                "usd_cash", "usdkrw_rate", "realized_pnl_krw", "unrealized_pnl_krw", "fx_pnl_krw", "commission_krw",
                "sell_tax_krw", "us_reg_fee_krw", "dividend_net_krw", "daily_return_twr", "cum_return_twr",
                "peak_equity_krw", "drawdown", "us_tax_reserve_krw", "broker_equity_krw", "recon_diff_krw",
                "recon_status", "note"]


def settle_date(trade_day: date, holidays: set[date] = frozenset()) -> date:
    """국내 T+2 결제일 (주말·휴장일 제외). 휴장일 캘린더는 자료팀 제공 예정."""
    d, n = trade_day, 0
    while n < 2:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in holidays:
            n += 1
    return d


def journal_index(records: list[dict]) -> dict[str, dict]:
    """증권사 주문번호(앞자리 0 제거) → {strategy_id, reason_code, client_order_id}"""
    orders = {r["order"]["client_order_id"]: r["order"] for r in records if r.get("event") == "order_request"}
    tech = {r.get("client_order_id") for r in records if r.get("event") == "tech_order"}
    idx = {}
    for r in records:
        if r.get("event") == "broker_response" and r.get("accepted") and r.get("broker_order_id"):
            cid = r["client_order_id"]
            o = orders.get(cid, {})
            sid = o.get("strategy_id", "")
            idx[str(r["broker_order_id"]).lstrip("0")] = {
                "client_order_id": cid, "strategy_id": sid,
                "reason_code": "T_TECH" if (sid == "T_TECH" or cid in tech) else ""}
    return idx


def trade_rows(day: date, broker_orders: list[dict], jidx: dict[str, dict], costs: CostModel, mode: str,
               account: str, market_of: dict[str, str] | None = None) -> list[dict]:
    """체결된 주문 → trades.csv 행. 수수료·세금은 체결내역 값이 없으면 비용모델 추정(note 표시)."""
    rows = []
    for i, o in enumerate(sorted(broker_orders, key=lambda x: int(x["odno"] or 0))):  # 주문번호 숫자순
        qty = int(o["filled_qty"])
        if qty <= 0:
            continue
        price = int(round(o["avg_price"]))
        gross = qty * price
        comm = o.get("commission")
        tax = o.get("sell_tax")
        est = comm is None or tax is None
        comm = costs.commission(gross) if comm is None else int(comm)
        tax = (costs.sell_tax(gross) if o["side"] == "sell" else 0) if tax is None else int(tax)
        net = (gross - comm - tax) if o["side"] == "sell" else -(gross + comm)
        meta = jidx.get(o["odno"].lstrip("0"))
        rows.append({
            "trade_id": f"{day:%Y%m%d}-{i + 1:04d}", "trade_date": day.isoformat(),
            "settle_date": settle_date(day).isoformat(), "account": account, "mode": mode,
            "book": "AUTO" if meta else "MANUAL", "market": (market_of or {}).get(o["symbol"], "KRX"),
            "currency": "KRW", "ticker": o["symbol"], "name": o.get("name", ""), "side": o["side"].upper(),
            "qty": qty, "price": price, "gross_amount": gross, "commission": comm, "sell_tax": tax,
            "sec_fee": 0, "finra_taf": 0, "other_fee": 0, "net_amount": net, "fx_rate": 1, "net_amount_krw": net,
            "order_id": o["odno"], "strategy_id": (meta or {}).get("strategy_id", ""),
            "reason_code": (meta or {}).get("reason_code", ""),
            "note": f"수수료·세금 추정({costs.source})" if est else ""})
    return rows


@dataclass
class ReconResult:
    status: str                 # OK / DIFF
    cash_expected: int
    cash_broker: int
    qty_diffs: dict[str, tuple[int, int]]   # 종목: (기대, 증권사)
    equity_broker: int
    diff_krw: int


def reconcile(open_state: dict, trades: list[dict], close_balance: dict) -> ReconResult:
    """시작점 + 당일 체결 = 마감 기대값 → 증권사 마감 잔고와 비교 (1원·1주 단위)."""
    cash = int(open_state["cash_d2"]) + sum(int(t["net_amount_krw"]) for t in trades)
    qty = {s: int(q) for s, q in open_state["qty"].items()}
    for t in trades:
        qty[t["ticker"]] = qty.get(t["ticker"], 0) + (t["qty"] if t["side"] == "BUY" else -t["qty"])
    broker_qty = {s: d["qty"] for s, d in close_balance.get("details", {}).items()}
    diffs = {s: (qty.get(s, 0), broker_qty.get(s, 0)) for s in set(qty) | set(broker_qty)
             if qty.get(s, 0) != broker_qty.get(s, 0)}
    cash_b = int(close_balance["cash_d2"])
    diff = cash_b - cash
    return ReconResult("OK" if diff == 0 and not diffs else "DIFF", cash, cash_b, diffs,
                       int(close_balance["total_equity"]), diff)


def position_rows(day: date, balance: dict, mode: str, account: str, manual_symbols: set[str],
                  market_of: dict[str, str] | None = None) -> list[dict]:
    eq = int(balance["total_equity"]) or 1
    out = []
    for s, d in sorted(balance.get("details", {}).items()):
        mv = int(d["market_value"]) or d["qty"] * d["close_price"]
        out.append({"date": day.isoformat(), "account": account, "mode": mode,
                    "book": "MANUAL" if s in manual_symbols else "AUTO", "ticker": s, "name": d.get("name", ""),
                    "market": (market_of or {}).get(s, "KRX"), "currency": "KRW", "qty": d["qty"],
                    "avg_cost": d["avg_cost"], "close_price": d["close_price"], "market_value": mv, "fx_rate": 1,
                    "market_value_krw": mv, "unrealized_pnl_krw": math.floor(mv - d["avg_cost"] * d["qty"]),
                    "weight": round(mv / eq, 6)})
    return out


def daily_rows(day: date, mode: str, account: str, open_state: dict, trades: list[dict], positions: list[dict],
               balance: dict, recon: ReconResult, prev: dict | None) -> list[dict]:
    """book 별 1행. AUTO/MANUAL 각각 체결·보유분으로 나눠 집계. 현금은 AUTO 에 귀속(전용 계좌 원칙, D-030)."""
    rows = []
    for book in ("AUTO", "MANUAL"):
        bt = [t for t in trades if t["book"] == book]
        bp = [p for p in positions if p["book"] == book]
        if book == "MANUAL" and not bt and not bp:
            continue
        pos_val = sum(p["market_value_krw"] for p in bp)
        cash = recon.cash_broker if book == "AUTO" else 0
        end = cash + pos_val
        start = (prev or {}).get(book, {}).get("end_equity_krw") or open_state.get("equity", {}).get(book, end)
        start = int(start)
        peak = max(int((prev or {}).get(book, {}).get("peak_equity_krw") or start), end)
        rows.append({
            "date": day.isoformat(), "account": account, "mode": mode, "book": book, "start_equity_krw": start,
            "cash_flow_krw": 0, "end_equity_krw": end, "krw_cash": cash, "usd_cash": 0, "usdkrw_rate": "",
            "realized_pnl_krw": "", "unrealized_pnl_krw": sum(p["unrealized_pnl_krw"] for p in bp),
            "fx_pnl_krw": 0, "commission_krw": sum(t["commission"] for t in bt),
            "sell_tax_krw": sum(t["sell_tax"] for t in bt), "us_reg_fee_krw": 0, "dividend_net_krw": 0,
            "daily_return_twr": round(end / start - 1, 8) if start else "", "cum_return_twr": "",
            "peak_equity_krw": peak, "drawdown": round(end / peak - 1, 8) if peak else "", "us_tax_reserve_krw": 0,
            "broker_equity_krw": recon.equity_broker if book == "AUTO" else "",
            "recon_diff_krw": recon.diff_krw if book == "AUTO" else "",
            "recon_status": recon.status if book == "AUTO" else "",
            "note": ("수량 불일치 " + json.dumps(recon.qty_diffs, ensure_ascii=False)) if recon.qty_diffs and book == "AUTO" else ""})
    return rows


def append_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


# ---------- 실측 비용 확정 (총괄 11/30: 추정 수수료 → 실제 수수료·제세금) ----------
@dataclass
class ActualCosts:
    trades: list[dict]          # 수수료를 실측으로 바꾼 trades 행
    est_cost: int               # 추정 수수료+세금 합계
    actual_cost: int            # 실측 수수료+세금 합계
    actual_commission: int
    sell_tax: int
    method: str                 # cash_delta | broker_fees_today
    rounding: str = ""          # per_leg_floor(건별 원 미만 절사) | proportional(금액 비례)
    observed_rate: float | None = None   # 건별 절사로 합계를 맞춘 요율

    @property
    def fee_estimate_diff(self) -> int:
        """추정 − 실측 (양수 = 추정이 더 큼)."""
        return self.est_cost - self.actual_cost


def apply_actual_costs(trades: list[dict], open_cash_d2: int, close_cash_d2: int,
                       broker_fees_today: int | None = None, fee_slack_krw: int = 10) -> tuple[ActualCosts | None, str]:
    """D+2 예수금 변동으로 하루 실제 비용을 역산해 trades 의 수수료를 확정한다. 실패하면 (None, 이유).

    실제 비용 = 시작 D+2 예수금 + 매도 대금 − 매수 대금 − 마감 D+2 예수금
    거래세는 법정 세율(추정과 같음, 원 미만 절사)로 두고, 나머지를 수수료로 보아 체결 금액 비례로 나눈다.
    원인 불명 차이를 비용으로 덮지 않도록 다음은 거부(FAIL 유지):
    - 수수료가 0 미만이거나 추정 수수료(0.15%) + 10원을 넘음 → 비용이 아닌 다른 차이(누락 체결 등)
    - 증권사가 준 당일 제비용(thdt_tlex_amt)이 있는데 역산값과 다름
    """
    if not trades:
        return None, "체결 없음"
    gross_flow = sum(int(t["gross_amount"]) * (1 if t["side"] == "SELL" else -1) for t in trades)
    actual = int(open_cash_d2) + gross_flow - int(close_cash_d2)
    est = sum(int(t["commission"]) + int(t["sell_tax"]) for t in trades)
    est_comm = sum(int(t["commission"]) for t in trades)
    tax = sum(int(t["sell_tax"]) for t in trades)
    fee = actual - tax
    if broker_fees_today is not None and int(broker_fees_today) != actual:
        return None, f"증권사 당일 제비용 {int(broker_fees_today):,}원 ≠ 예수금 변동 역산 {actual:,}원"
    if fee < 0 or fee > est_comm + fee_slack_krw:
        return None, (f"역산 수수료 {fee:,}원이 범위(0~추정 {est_comm:,}원+{fee_slack_krw}원) 밖 — "
                      "수수료가 아닌 차이(누락 체결 등) 가능성")
    grosses = [int(t["gross_amount"]) for t in trades]
    rate = per_leg_floor_rate(grosses, fee)
    if rate is not None:     # 회계팀 기준(11/30): 증권사처럼 건별 원 미만 절사 — 한 요율로 합계가 정확히 맞을 때
        alloc = [math.floor(g * rate) for g in grosses]
        how = f"건별 원 미만 절사, 관측 요율 {float(rate) * 100:.5f}%"
    else:                    # 한 요율로 맞출 수 없으면(건별 최소수수료 등) 금액 비례 배분 — 회계팀 확인 대상
        total_gross = sum(grosses) or 1
        alloc = [fee * g // total_gross for g in grosses]
        big = max(range(len(trades)), key=lambda i: grosses[i])
        alloc[big] += fee - sum(alloc)
        how = "건별 절사로 합계를 맞출 요율 없음 → 금액 비례 배분(회계팀 확인 필요)"
    out = []
    for t, c in zip(trades, alloc):
        n = dict(t)
        gross, tx = int(t["gross_amount"]), int(t["sell_tax"])
        n["commission"] = c
        n["net_amount"] = n["net_amount_krw"] = (gross - c - tx) if t["side"] == "SELL" else -(gross + c)
        n["note"] = (f"수수료 실측 {c:,}원(D+2 예수금 변동 일 합계, {how}, 추정 {int(t['commission']):,}원)"
                     + (" · 거래세 법정세율" if t["side"] == "SELL" else ""))
        out.append(n)
    return ActualCosts(out, est, actual, fee, tax,
                       "broker_fees_today" if broker_fees_today is not None else "cash_delta",
                       "per_leg_floor" if rate is not None else "proportional",
                       float(rate) if rate is not None else None), ""


def per_leg_floor_rate(grosses: list[int], total_fee: int):
    """Σ floor(체결금액_i × r) == total_fee 인 가장 작은 요율 r (Fraction). 없으면 None.
    합계는 r 에 대해 계단식으로 늘므로, 계단이 바뀌는 점(k / 체결금액_i) 중에서 찾는다."""
    from fractions import Fraction
    gs = [g for g in grosses if g > 0]
    if not gs or total_fee < 0:
        return None
    if total_fee == 0:
        return Fraction(0)
    total = sum(gs)
    cands = set()
    for g in gs:
        k0 = total_fee * g // total
        for k in range(max(0, k0 - len(gs) - 1), k0 + len(gs) + 2):
            cands.add(Fraction(k, g))
    for r in sorted(cands):
        if sum(math.floor(g * r) for g in gs) == total_fee:
            return r
    return None


def read_csv_rows(path: Path, date_field: str, day: str) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        return [r for r in csv.DictReader(fh) if r.get(date_field) == day]


def replace_csv_rows(path: Path, fields: list[str], date_field: str, day: str, rows: list[dict]) -> None:
    """같은 날짜 행을 지우고 새 행으로 바꾼다(재마감용). 다른 날짜 행은 그대로."""
    keep = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as fh:
            keep = [r for r in csv.DictReader(fh) if r.get(date_field) != day]
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(keep + rows)
    tmp.replace(path)
