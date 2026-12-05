"""리포트 — 상세(report.md)와 대표용 한 장 요약(summary_1page.md, 판정표 ② 양식)."""

from __future__ import annotations

from pathlib import Path

from .metrics import daily_histogram, monthly

LIMITS_LINE = ("> ⚠ 한계: **1년·단일 국면(급등 후 급락)·생존편향(기간 중 상장폐지 종목 없음)·현재 구성종목 기준** "
               "데이터입니다. 결과는 예비 판정이며 모의 전진 검증(3개월 이상)으로 확인해야 합니다.")

RUN_ROWS = [
    ("base", "IS", "학습(IS) · D-063 기본"),
    ("base", "OOS", "검증(OOS) · D-063 기본"),
    ("base", "FULL", "전체 · D-063 기본"),
    ("slip2", "FULL", "전체 · 슬리피지 2배"),
    ("delay", "FULL", "전체 · 1분 늦게 체결"),
    ("cost2", "FULL", "전체 · 비용 2배(수수료·세금·슬리피지)"),
    ("aux", "IS", "학습(IS) · D_COMMON 0.10/0.20"),
    ("aux", "OOS", "검증(OOS) · D_COMMON 0.10/0.20"),
    ("aux", "FULL", "전체 · D_COMMON 0.10/0.20"),
    ("aux_slip2", "FULL", "전체 · D_COMMON 슬리피지 2배"),
    ("aux_delay", "FULL", "전체 · D_COMMON 1분 늦게"),
    ("small", "FULL", "전체 · 15만 원 계좌 · D-063"),
    ("small_aux", "FULL", "전체 · 15만 원 계좌 · D_COMMON"),
    ("v4", "FULL", "전체 · V4 축소 유니버스(상위 38→15)"),
    ("v4", "OOS", "검증(OOS) · V4 축소 유니버스"),
]


def p(x, d=2) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def pu(x, d=1) -> str:
    return "—" if x is None else f"{x * 100:.{d}f}%"


def f(x, d=2) -> str:
    if x is None:
        return "—"
    if x == float("inf"):
        return "∞"
    return f"{x:.{d}f}"


def won(x) -> str:
    return "—" if x is None else f"{x:+,.0f}원"


def man(x) -> str:
    return "—" if x is None else f"{x / 10_000:+,.1f}만"


def _jval(r) -> str:
    v = r["value"]
    if isinstance(v, str):
        return v
    if v is None:
        return "—"
    if r["id"] in ("J1", "J4"):
        return p(v)
    if r["id"] in ("J6", "J11"):
        return won(v)
    if r["id"] == "J10":
        return f"상위 {v * 100:.1f}%"
    return f(v)


def write_reports(out: Path, meta: dict, R: dict, judgments: dict, grid: list[dict]) -> None:
    sid = "+".join(meta["strategies"])
    base = R[("base", "FULL")]
    L = [f"# {sid} 분봉 백테스트 리포트 — {meta['run_id']}", "", LIMITS_LINE, ""]
    if meta["warnings"]:
        L += ["**데이터 경고**"] + [f"- {w}" for w in meta["warnings"]] + [""]
    L += ["## 1. 메타", "", "| 항목 | 값 |", "|---|---|",
          f"| 전략 | {sid} |",
          f"| 선택 조합 | `{meta['chosen']}` {'(고원 없음 ⚠)' if not meta['plateau_ok'] else ''} |",
          f"| 데이터 | {meta['data_days'][0]} ~ {meta['data_days'][1]} ({meta['data_days'][2]}거래일), {meta['n_symbols']}종목, 해시 `{meta['data_hash']}` |",
          f"| 구간 | IS {meta['periods']['is_start']}~{meta['periods']['is_end']} / OOS {meta['periods']['oos_start']}~{meta['periods']['oos_end']} |",
          f"| 국면 경계 | 상승 ~{meta['regime_peak']} / 하락 그 뒤 ({meta['regime_source']}) |",
          f"| 하루 평균 관심 종목 | {meta['avg_picks_per_day']:.1f}개 (D_COMMON §2: 갭 −6~+8%, RVOL15 ≥ 2.0, 상위 15) |",
          f"| 거래대금 | 분봉 cum_value 누적 차분(자료팀 로더 규칙). 없으면 종가×거래량 근사 |",
          f"| 코드 커밋 | `{meta['commit']}` |",
          f"| 총 시행 횟수(trial_log) | **{meta['total_trials']}** |",
          f"| 실행 시간 | {meta['elapsed_sec']}초 |", ""]

    # 판정
    L += ["## 2. 판정 (DAYTRADING_BACKTEST_JUDGMENT §1.5)", "",
          f"- **D-063 기본 비용(슬리피지 0.05/0.10)**: **{judgments['base']['overall']}**",
          f"- 보조 D_COMMON 비용(슬리피지 0.10/0.20): **{judgments['aux']['overall']}**", "",
          "| # | 항목 | D-063 기본 | 판정 | D_COMMON 보조 | 판정 | 비고 |", "|---|---|---|---|---|---|---|"]
    for a, b in zip(judgments["base"]["rows"], judgments["aux"]["rows"]):
        L.append(f"| {a['id']} | {a['name']} | {_jval(a)} | {a['verdict']} | {_jval(b)} | {b['verdict']} | {a['note'] or b['note']} |")
    L += ["", "- J2·J4·J6~J9·J11 은 전체 기간(IS+OOS), J1·J5·J12 는 OOS 기준. J6·J7 스트레스는 선택 조합으로 전체 기간 1회.", ""]

    # 실행별 요약
    L += ["## 3. 실행별 요약 (선택 조합)", "",
          "| 실행 | 거래 | 거래/일 | 승률 | 거래당 순수익 | 비용 전 | 비용 | PF | 순손익 | 수익률 | 샤프 | MDD |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, per, name in RUN_ROWS:
        if (k, per) not in R:
            continue
        s = R[(k, per)]["stats"]
        L.append(f"| {name} | {s.get('trades', 0)} | {f(s.get('trades_per_day'))} | {pu(s.get('win_rate'))} | "
                 f"{p(s.get('avg_net_ret'))} | {p(s.get('avg_gross_ret'))} | {p(s.get('avg_cost_ret'))} | {f(s.get('pf'))} | "
                 f"{won(s.get('net_pnl'))} | {p(s.get('total_ret'))} | {f(s.get('sharpe'))} | {p(s.get('mdd'))} |")
    sb, sv = R[("base", "FULL")]["stats"], R[("v4", "FULL")]["stats"]
    L += ["", f"- **V4 축소 유니버스 vs 기본**: 거래 {sv.get('trades', 0)} vs {sb.get('trades', 0)}건, 거래당 순수익 "
              f"{p(sv.get('avg_net_ret'))} vs {p(sb.get('avg_net_ret'))} (모의 12/7 MVP 는 V4 규칙)", ""]

    # 국면
    L += ["## 4. 상승·하락 구간 (전체 기간, 선택 조합)", "", "| 비용 | 구간 | 거래 | 승률 | 거래당 순수익 | 순손익 | 샤프 |", "|---|---|---|---|---|---|---|"]
    for col, lab in (("base", "D-063"), ("aux", "D_COMMON")):
        for seg, sl in (("up", "상승"), ("down", "하락")):
            s = judgments[col][seg]
            L.append(f"| {lab} | {sl} | {s.get('trades', 0)} | {pu(s.get('win_rate'))} | {p(s.get('avg_net_ret'))} | "
                     f"{won(s.get('net_pnl'))} | {f(s.get('sharpe'))} |")
    L.append("")

    # 목표 T1~T7
    L += ["## 5. 하루 +5% 목표 (EVALUATION §3.6 T1~T7, 전체 기간 · D-063 기본)", ""]
    s = base["stats"]
    L += ["| 지표 | 값 |", "|---|---|",
          f"| T1 장중 +5% 도달 | {s.get('T1_reach_days', 0)}일 / {s.get('days', 0)}거래일 ({pu(s.get('T1_reach_ratio'))}) |",
          f"| T2 마감 +5% 이상 | {s.get('T2_close_days', 0)}일 ({pu(s.get('T2_close_ratio'))}) |",
          f"| T3 도달 시각(30분 구간) | {s.get('T3_reach_time') or '—'} |",
          f"| T4 도달 후 추가(마감 − 5%) | 평균 {p(s.get('T4_after_mean'))} · 중앙 {p(s.get('T4_after_median'))} · 최대 {p(s.get('T4_after_max'))} |",
          f"| T5 도달 후 반납(최고 − 마감) | 평균 {p(s.get('T5_giveback_mean'))} · 최대 {p(s.get('T5_giveback_max'))} · 마감 +5% 미만 {s.get('T5_closed_below5', 0)}일 |",
          f"| T6 미도달일 마감 손익 | 하위5% {p(s.get('T6_p05'))} · 중앙 {p(s.get('T6_median'))} · 상위5% {p(s.get('T6_p95'))} · −3% 도달 {s.get('T6_touch3_days', 0)}일 · −5% 한도 {s.get('T6_halt_days', 0)}일 |",
          f"| T7 필요 조건 대비 | 거래당 순수익 × 하루 거래 × 20% = 5%의 {pu(s.get('T7_ratio'))} |", ""]

    # 월별
    L += ["## 6. 월별 순손익 (전체 기간 · D-063 기본)", "", "| 월 | 거래일 | 진입 | 순손익 | 월 수익률 |", "|---|---|---|---|---|"]
    for m in monthly(base["daily"]):
        L.append(f"| {m['month']} | {m['days']} | {m['entries']} | {won(m['pnl'])} | {p(m['ret'])} |")
    L.append("")

    # 일별 분포
    zero = sum(1 for r in base["daily"] if not r["entries"])
    L += ["## 7. 일별 손익 분포 (거래한 날, 전일 마감 자산 대비)", "",
          f"- 거래 없는 날 {zero}일 / 전체 {len(base['daily'])}일 · 최고 {p(s.get('best_day'))} · 최저 {p(s.get('worst_day'))} · "
          f"하위5% {p(s.get('daily_p05'))} · 중앙 {p(s.get('daily_median'))} · 상위5% {p(s.get('daily_p95'))}", "",
          "| 구간 | 일수 |", "|---|---|"]
    for lab, c in daily_histogram(base["daily"]):
        L.append(f"| {lab} | {c} |")
    L += ["", f"- 최대 낙폭 {p(s.get('mdd'))} ({s.get('mdd_from')} → {s.get('mdd_to')}) · 내부 −2% 신규 중단 {s.get('soft_stop_days', 0)}일 · "
              f"−3% 도달 {s.get('touch3_days', 0)}일(연환산 {f(s.get('touch3_per_year'), 1)}) · −5% 한도 {s.get('halt_days', 0)}일", ""]

    # 무작위
    b = meta["bench"]
    L += ["## 8. 무작위 진입 비교 (D01 §9 · EVALUATION §3.4)", "",
          f"- 같은 날·같은 관심 목록에서 전략 진입 수(최대 3)만큼 무작위 종목을 09:30 매수 → 15:10 매도, {b['runs']}회(seed {b['seed']})",
          f"- 전략 샤프 {f(b['strategy_sharpe'])} vs 무작위 중앙 {f(b['rand_sharpe_p50'])} · 95분위 {f(b['rand_sharpe_p95'])} → **상위 {f((b['top_pct_sharpe'] or 0) * 100, 1)}%**",
          f"- 전략 일수익 합 {p(b['strategy_sum_ret'])} vs 무작위 중앙 {p(b['rand_sum_ret_p50'])} · 95분위 {p(b['rand_sum_ret_p95'])} → 상위 {f((b['top_pct_sum_ret'] or 0) * 100, 1)}%", ""]

    # 그리드
    if grid:
        keys = list(grid[0]["params"])
        L += ["## 9. IS 파라미터 그리드 (D-063 기본, 고원 = 이웃 평균)", "",
              "| " + " | ".join(keys) + " | 거래 | 거래당 순수익 | 샤프 | 이웃 평균 | 이웃 양수 |", "|" + "---|" * (len(keys) + 5)]
        for r in grid:
            st = r["stats"]
            mark = " ◀" if r["params"] == meta["chosen"].get(meta["strategies"][0]) else ""
            L.append("| " + " | ".join(str(r["params"][k]) for k in keys) +
                     f" | {st.get('trades', 0)} | {p(st.get('avg_net_ret'))} | {f(st.get('sharpe'))} | {p(r['nb_mean'])}{mark} | {r['nb_pos']}/{r['nb_n']} |")
        L.append("")

    # 거래 세부
    L += ["## 10. 거래 세부 (전체 · D-063 기본)", "",
          f"- 청산 사유: {s.get('exit_reasons', {})} (X_BREAK = D02 추세 이탈 X_STOP)",
          f"- 평균 보유 {f(s.get('avg_hold_min'), 1)}분 · 평균 R {f(s.get('avg_r'))} · 같은 종목 하루 최대 왕복 {s.get('max_symbol_roundtrips', 0)}회",
          f"- 비용 합계: 수수료 {won(s.get('commission'))} · 세금 {won(s.get('tax'))} · 슬리피지 {won(s.get('slippage'))} · 비용 전 손익 {won(s.get('gross_pnl'))}",
          f"- 신호 {s.get('signals', 0)}건 · 진입 못한 사유: {s.get('rejects', {})}",
          f"- 관심 종목 선정 제외(종목·일): {meta['selection_excluded']}", "",
          "## 11. 체결·규칙 가정", "",
          "- 신호는 봉 종가 확정 뒤 판정, 시장성 진입 = 다음 봉 시가 × (1 + 슬리피지), 다음 봉 시가 > 신호 종가 × 1.005 또는 다음 1분 봉 없음 → 취소(재시도 없음)",
          "- 지정가 진입 = 이후 5분 봉 저가 ≤ 지정가 − 1틱일 때 지정가로 체결(슬리피지 없음). 익절도 1틱 관통, 진입 10분 뒤부터",
          "- 손절 = 봉 저가 ≤ 손절가 → min(봉 시가, 손절가) × (1 − 슬리피지). 같은 봉 손절·익절은 손절 먼저. 체결 봉 안 손절도 판정(보수적)",
          "- +1R 도달 봉의 다음 봉부터 손절 = 진입가 × 1.007(D02 1.006). 15:10 봉 시가 시간 청산, 15:20 이후·동시호가 봉은 신호·체결에 쓰지 않음",
          "- 관문: 동시 3종목(전략별 2), 하루 8건(전략별 4), 같은 종목 왕복 2회(D01 1회), 신규 09:15~(신호 봉 ≤ 14:30), −2% 신규 중단, −5% 한도 → 전량 청산·그날 종료",
          "- +5% 규칙(D_COMMON §9): 도달 시 보유 손절 → 진입가 × 1.007, 보호선 max(+3%, 최고 − 2%p), 이탈 시 전량 청산 → 이후 1건 위험 0.25%·동시 1종목, 도달 후 추가 진입은 1건 위험 0.5%·RVOL15 ≥ 3",
          "- 수량: 슬롯 = 자산 ÷ 5 의 110% 이하 정수 주(0주면 1주 ≤ 자산 30% 일 때 1주), 1건 위험 ≤ 2%, 1회 주문 ≤ 직전 15분 평균 1분 거래대금의 5%",
          "- 비용: 수수료 편도 0.15% + 매도세 0.20% + 슬리피지(시장성만). 원 미만 절사는 하지 않음(실수 계산)",
          "- 일중 손익(T1·한도 판정) = 실현 + 미실현(최근 봉 종가, 매도 수수료·세금 차감) − 비용, 전일 마감 자산 대비", ""]
    (out / "report.md").write_text("\n".join(L), encoding="utf-8")
    write_one_page(out, meta, R, judgments)


def write_one_page(out: Path, meta: dict, R: dict, judgments: dict) -> None:
    sid = "+".join(meta["strategies"])
    full, oos = R[("base", "FULL")]["stats"], R[("base", "OOS")]["stats"]
    small_full = R[("small", "FULL")]["stats"]
    j = judgments["base"]
    bad = [f"{r['id']} {r['name']}" for r in j["rows"] if r["verdict"] != "채택"]
    reason = "모든 기준 충족" if not bad else ("미달: " + ", ".join(bad[:4]) + (" 외" if len(bad) > 4 else ""))
    cost = full.get("commission", 0) + full.get("tax", 0) + full.get("slippage", 0)
    gross = full.get("gross_pnl", 0)
    dd_from, dd_to = full.get("mdd_from"), full.get("mdd_to")
    months = monthly(R[("base", "FULL")]["daily"])
    mx = max([abs(m["pnl"]) for m in months] + [1])
    bars = [f"   {m['month']}  {m['pnl'] / 10_000:+9.1f}만  " + ("█" * int(round(10 * abs(m['pnl']) / mx)) if m['pnl'] >= 0
            else "-" + "░" * int(round(10 * abs(m['pnl']) / mx))) for m in months]
    delay, slip2 = R[("delay", "FULL")]["stats"], R[("slip2", "FULL")]["stats"]
    nxt = {"채택": "모의 운용 대상(PAPER-D v1.0)", "보류": "Q-T18 결정에 따름(보류 전략 모의 여부)", "폐기": "이 버전 종료"}[j["overall"]]
    L = [f"# [{sid}] 판정: **{j['overall']}** — {reason}", "", LIMITS_LINE, "",
         f"조건: {meta['periods']['is_start']} ~ {meta['periods']['oos_end']}, 운용 금액 1,000만 원(괄호 안은 15만 원 기준), 비용 전부 차감 "
         f"(수수료 0.15%×2 + 매도세 0.20% + 슬리피지 대형 0.05%·그 밖 0.10%). 선택 조합 `{meta['chosen']}`", "",
         "```",
         "1) 이 기간 모의로 돌렸다면",
         f"   - 전체 기간 순손익: {man(full.get('net_pnl'))} 원 ({p(full.get('total_ret'))})  [15만 원: {won(small_full.get('net_pnl'))} ({p(small_full.get('total_ret'))})]",
         "     ← 학습 구간이 섞여 있어 실제보다 좋게 나오는 숫자",
         f"   - 검증 구간({meta['periods']['oos_start'][5:]}~{meta['periods']['oos_end'][5:]})만: {man(oos.get('net_pnl'))} 원 ({p(oos.get('total_ret'))}) ← 실제에 더 가까운 숫자",
         f"   - 비용 합계: 수수료 {man(full.get('commission'))} / 세금 {man(full.get('tax'))} / 슬리피지 {man(full.get('slippage'))}"
         f" (비용 전 매매 손익 {man(gross)}의 {f(cost / gross * 100, 0) + '%' if gross > 0 else '— (비용 전 손익 ≤ 0)'})",
         f"   - 거래 {full.get('trades', 0)}건(하루 평균 {f(full.get('trades_per_day'), 1)}건), 승률 {pu(full.get('win_rate'))}, 거래당 평균 순수익 {p(full.get('avg_net_ret'))}",
         f"   - 가장 많이 잃은 구간: {p(full.get('mdd'))} ({dd_from} ~ {dd_to})",
         "",
         "2) 월별 순손익 (만 원)", *bars,
         "",
         "3) 하루 +5% 목표",
         f"   - +5% 장중 도달: {full.get('T1_reach_days', 0)}일 / {full.get('days', 0)}거래일 ({pu(full.get('T1_reach_ratio'))}) · 마감까지 유지 {full.get('T2_close_days', 0)}일",
         f"   - 도달한 날 평균 마감 손익 {p((full.get('T4_after_mean') + 0.05) if full.get('T4_after_mean') is not None else None)} · 일중 손실 한도(−5%) 발동 {full.get('halt_days', 0)}일 · −3% 도달 {full.get('touch3_days', 0)}일",
         "",
         f"4) 스트레스: 슬리피지 2배 → 순손익 {man(slip2.get('net_pnl'))}·PF {f(slip2.get('pf'))}, 1분 늦게 → {man(delay.get('net_pnl'))}, 최고 5일 빼면 → {man(full.get('net_ex_top5'))}",
         f"   보조 비용(D_COMMON 슬리피지 0.10/0.20) 판정: {judgments['aux']['overall']} · 무작위 진입 대비 샤프 상위 {f((meta['bench']['top_pct_sharpe'] or 0) * 100, 1)}%",
         f"5) 다음 할 일: {nxt}",
         "```", "",
         f"총 시행 {meta['total_trials']}회 · 데이터 해시 `{meta['data_hash']}` · 코드 `{meta['commit']}` · 상세: report.md"]
    (out / "summary_1page.md").write_text("\n".join(L), encoding="utf-8")
