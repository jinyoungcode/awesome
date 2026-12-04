"""D01·D02 검증용 분봉 예제와 기대 신호 생성 (매매팀, 2026-12-02).

프로그램팀 분봉 엔진의 단위 테스트 입력으로 씁니다. 규칙은 strategies/D_COMMON.md, D01_ORB_KR.md, D02_VWAP_PULLBACK_KR.md.
- ts = 봉 시작 시각, 1분 거래대금 = 종가 × 거래량 (D01 §11.1)
- 신호는 봉 종가 판정, 진입은 다음 봉
실행: python gen_vectors.py  → d01_case*.csv, d02_case1.csv, expected.json
"""
import csv, json, math
from pathlib import Path

OUT = Path(__file__).parent

def tick(p):
    for lim, t in [(2000,1),(5000,5),(20000,10),(50000,50),(200000,100),(500000,500)]:
        if p < lim: return t
    return 1000

def ceil_tick(p):
    t = tick(p); return int(math.ceil(p / t) * t)

def write(name, bars):
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["ts","symbol","open","high","low","close","volume","session"])
        for b in bars: w.writerow(b)

def mk(sym, hhmm, o, h, l, c, v):
    return [f"2026-06-15 {hhmm}:00", sym, o, h, l, c, v, "CONTINUOUS"]

def hm(m):  # minutes after 09:00
    return f"{9 + m // 60:02d}:{m % 60:02d}"

def vwap(bars):
    num = sum((b[3] + b[4] + b[5]) / 3 * b[6] for b in bars); den = sum(b[6] for b in bars)
    return num / den

# ---------------- D01 case 1: 정상 돌파 (or 15, vol_mult 1.5, stop 2%) ----------------
S = "TEST01"; prev_close = 10000
bars = []
# OR 09:00~09:14: 고가 최대 10,300, 저가 최소 10,050, 거래량 20,000
or_path = [(10100,10200,10050,10150),(10150,10300,10100,10250)] + [(10200,10280,10150,10220)]*13
# 09:00 봉 = 시가 단일가 포함 → 거래량 300,000 (E4 평균에서 제외돼야 함, D01 v0.4)
for i,(o,h,l,c) in enumerate(or_path): bars.append(mk(S, hm(i), o,h,l,c, 300000 if i == 0 else 20000))
# 09:15~09:31: 범위 안, 거래량 15,000 (09:20 봉: 종가 10,310 돌파지만 거래량 부족 → 신호 아님)
for i in range(15, 32):
    if i == 20: bars.append(mk(S, hm(i), 10250, 10320, 10240, 10310, 15000))
    else:       bars.append(mk(S, hm(i), 10220, 10280, 10200, 10240, 15000))
# 09:32 돌파 봉: 종가 10,350, 거래량 45,000
bars.append(mk(S, hm(32), 10280, 10360, 10270, 10350, 45000))
# 09:33 진입 봉, 이후 몇 봉
bars.append(mk(S, hm(33), 10360, 10400, 10340, 10380, 30000))
for i in range(34, 40): bars.append(mk(S, hm(i), 10380, 10420, 10360, 10400, 20000))
write("d01_case1.csv", bars)

orb = [b for b in bars if b[0][11:16] < "09:15"]
or_high = max(b[3] for b in orb); or_low = min(b[4] for b in orb)
or_avg_bars = [b for b in orb if b[0][11:16] != "09:00"]  # D01 v0.4: 09:00 봉 제외
or_avg_val = sum(b[5]*b[6] for b in or_avg_bars) / len(or_avg_bars)
or_avg_incl_0900 = sum(b[5]*b[6] for b in orb) / len(orb)
sig = None; checks = []
for b in bars:
    t = b[0][11:16]
    if t < "09:15" or t > "11:00": continue
    upto = [x for x in bars if x[0] <= b[0]]
    val = b[5]*b[6]; vw = vwap(upto)
    if b[5] > or_high:
        ok = val >= 1.5*or_avg_val and b[5] > vw
        checks.append({"bar": t, "close": b[5], "value": val, "need_value": 1.5*or_avg_val, "vwap": round(vw,2), "signal": ok})
        if ok and sig is None: sig = t; break
entry_bar = [b for b in bars if b[0][11:16] == "09:33"][0]
entry_limit_cap = 10350 * 1.005
entry = 10350 + tick(10350)   # 매도1호가 근사 = 신호 봉 종가, +1틱 (분봉 테스트에서는 다음 봉 시가 체결로 대체 가능)
bt_fill = entry_bar[2]        # 백테스트: 다음 봉 시가 (슬리피지 전)
stop = max(or_low, bt_fill * 0.98)
R = bt_fill - stop
exp_d01_1 = {
  "symbol": S, "prev_close": prev_close, "or_minutes": 15, "or_high": or_high, "or_low": or_low,
  "or_range_pct": round((or_high/or_low - 1)*100, 3),
  "or_avg_1min_value": or_avg_val, "or_avg_1min_value_if_0900_included_WRONG": or_avg_incl_0900, "breakout_checks": checks, "signal_bar": sig,
  "entry_bar": "09:33", "backtest_fill_before_slippage": bt_fill,
  "backtest_fill_after_slippage_KOSPI_0.10pct": round(bt_fill*1.001, 2),
  "init_stop_on_raw_fill": round(stop, 2), "R": round(R, 2),
  "target_2R_tick_ceil": ceil_tick(bt_fill + 2*R),
  "note": "E4 평균은 09:01~09:14 봉(09:00 시가 단일가 봉 제외). 09:00을 넣으면 평균이 커져 09:32 신호가 사라짐(틀린 구현 판별용). 09:20 봉은 종가 10,310 > OR_high 이지만 거래대금 부족으로 신호 아님. 첫 신호는 09:32 → 09:33 시가 체결."
}

# ---------------- D01 case 2: OR 폭 1% 미만 → 그날 제외 ----------------
S2 = "TEST02"; bars2 = []
for i in range(15): bars2.append(mk(S2, hm(i), 20000, 20100, 19950, 20050, 10000))
for i in range(15, 30): bars2.append(mk(S2, hm(i), 20050, 20300, 20050, 20250, 40000))
write("d01_case2.csv", bars2)
or2h = max(b[3] for b in bars2[:15]); or2l = min(b[4] for b in bars2[:15])
exp_d01_2 = {"symbol": S2, "or_high": or2h, "or_low": or2l, "or_range_pct": round((or2h/or2l-1)*100,3),
             "signal_bar": None, "reason": "OR 폭 0.752% < min_or_range 1% → 그날 D01 대상 제외"}

# ---------------- D02 case 1: VWAP 눌림 반등 (up 3%, above 30분, touch 0.3%) ----------------
S3 = "TEST03"; pc3 = 20000; b3 = []
# 09:00~09:59: 20,300 → 21,000 상승, 이후 10:00~10:37 21,000 부근 횡보 (VWAP 위)
p = 20300
for i in range(60):
    o = p; c = p + 10 if i % 2 == 0 else p + 15
    c = min(c, 21000); h = c + 50; l = o - 50
    b3.append(mk(S3, hm(i), o, h, l, c, 30000)); p = c
for i in range(60, 98):   # 10:00~10:37
    b3.append(mk(S3, hm(i), 21000, 21050, 20900, 21000, 20000))
write_rows = list(b3)
vw_before = vwap(write_rows)
touch_low = ceil_tick(vw_before * 1.003) - tick(vw_before)   # VWAP*1.003 이하가 되도록
touch_close = ceil_tick(vw_before * 1.0) + tick(vw_before)    # VWAP 위
b3.append(mk(S3, hm(98), 21000, max(21000, touch_close), touch_low, touch_close, 20000))   # 10:38 터치 봉
hi_prev = max(21000, touch_close)
sig_close = hi_prev + tick(hi_prev)
b3.append(mk(S3, hm(99), touch_close, sig_close, touch_close, sig_close, 25000))         # 10:39 반등 봉 → 신호
b3.append(mk(S3, hm(100), sig_close, sig_close + 50, sig_close - 100, sig_close, 20000))   # 10:40 (지정가 체결 확인용: 저가가 L보다 1틱 이상 낮음)
write("d02_case1.csv", b3)

def d02_eval(bars, pc):
    out = []
    for k, b in enumerate(bars):
        t = b[0][11:16]
        if t < "10:00" or t > "14:30": continue
        upto = bars[:k+1]; vw = vwap(upto)
        e2 = b[5] >= pc * 1.03
        prev30 = bars[k-30:k]
        e3 = all(x[5] > vwap(bars[:bars.index(x)+1]) for x in prev30[:-3])
        last3 = bars[k-3:k]
        e4 = any(x[4] <= vwap(bars[:bars.index(x)+1]) * 1.003 for x in last3)
        e5 = all(x[5] >= vwap(bars[:bars.index(x)+1]) * 0.995 for x in last3)
        e6 = b[5] > bars[k-1][3]
        if e2 and e3 and e4 and e5 and e6:
            out.append({"bar": t, "close": b[5], "vwap": round(vw, 2), "prev_high": bars[k-1][3]})
    return out
sigs3 = d02_eval(b3, pc3)
first = sigs3[0] if sigs3 else None
exp_d02_1 = {"symbol": S3, "prev_close": pc3, "up_threshold": 0.03, "signals": sigs3,
             "first_signal": first,
             "entry": "지정가 L = 신호 봉 종가, 5분 유지. 10:40 봉 저가가 L보다 1틱 이상 낮으면 L로 체결",
             "stop_rule": "max(VWAP_신호시점 × (1 − 0.010), entry × (1 − 0.025))"}
if first:
    L = first["close"]; exp_d02_1["entry_limit"] = L
    exp_d02_1["filled_on_1040"] = b3[-1][4] <= L - tick(L)
    exp_d02_1["init_stop"] = round(max(first["vwap"]*0.99, L*0.975), 2)

json.dump({"d01_case1": exp_d01_1, "d01_case2": exp_d01_2, "d02_case1": exp_d02_1},
          open(OUT / "expected.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print(json.dumps({"d01_case1": {k: exp_d01_1[k] for k in ("or_high","or_low","signal_bar","backtest_fill_before_slippage","init_stop_on_raw_fill","R","target_2R_tick_ceil")},
                  "d01_case2": exp_d01_2["signal_bar"], "d02_first": first, "d02_more": exp_d02_1.get("init_stop")}, ensure_ascii=False, indent=1))
