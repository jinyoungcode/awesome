"""분봉 백테스트 입력 준비 — 자료팀 `clean/minute_kr` 직접 읽기 (D-063 P1 §2, 자료팀 minute_loader 와 같은 규칙).

읽기 규칙 (DATA_DICTIONARY §7-1, `teams/02-data/collectors/stockking_data/minute_loader.py`):
- 파일: <data>/clean/minute_kr/date=YYYY-MM-DD/<종목>.csv.gz, 열 date,symbol,time,open,high,low,close,volume,cum_value
  (매매팀 테스트 벡터 형식 ts,symbol,...,session 도 읽음)
- time = 봉 **시작** 시각. session: 09:00 ≤ t < 15:20 CONTINUOUS / 15:20 ≤ t < 15:40 CLOSE_AUCTION / 그 밖 제외
- 1분 거래대금 = cum_value 누적 차분(없으면 None → 전략 코드가 종가×거래량 근사)
- **CLOSE_AUCTION 봉은 신호·체결에 쓰지 않는다**(D01 §11.1). 전일 종가 계산에만 쓴다.
- 결측 봉을 앞 값으로 채우지 않는다.

준비 단계(한 번만, 캐시):
  A. 날짜별로 전 종목 요약(시가·종가·하루 거래대금·09:00~09:14 거래대금) — 병렬
  B. D_COMMON §2 관심 종목(갭 −6~+8%, RVOL15 ≥ 2.0 상위 15) 날짜별 선정 + 제외 사유 집계
  C. 선정된 종목·날짜와 지수 대용 ETF(069500·229200)의 분봉만 다시 읽어 보관
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import os
import pickle
import re
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

PREP_VERSION = "p1-minute-prep-v2"
V4_WATCH = 38                   # PAPER_D_START §1.1: 전일 거래대금 상위 38 (구독 40 − ETF 2)

# D_COMMON §2 (고정값 — 백테스트로 튜닝하지 않음)
GAP_MIN, GAP_MAX = -0.06, 0.08
RVOL_MIN = 2.0
TOP_N = 15
MIN_PRICE = 2_000
MIN_ADV20 = 5_000_000_000       # 20일 평균 거래대금 50억 원
LISTING_MIN_DAYS = 60
RVOL_LOOKBACK = 20
RVOL_MIN_OBS = 15               # 직전 20거래일 중 최소 관측일 (결측 많은 종목 제외)

KOSPI_PROXY, KOSDAQ_PROXY = "069500", "229200"     # KODEX 200 · KODEX 코스닥150 (R11 지수 대용, D01 §11.1)
INDEX_PROXIES = (KOSPI_PROXY, KOSDAQ_PROXY)


def session_of(t: str) -> str:
    if t < "09:00":
        return "PRE_OPEN"
    if t < "15:20":
        return "CONTINUOUS"
    if t < "15:40":
        return "CLOSE_AUCTION"
    return "AFTER_HOURS"


def hm_to_min(t: str) -> int:
    return int(t[:2]) * 60 + int(t[3:5])


def min_to_hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


# 봉 튜플: (t "HH:MM", open, high, low, close, volume, value|None)
BarT = tuple


def read_day_file(path: Path) -> tuple[list[BarT], BarT | None]:
    """(CONTINUOUS 봉 목록, CLOSE_AUCTION 봉 또는 None). 시간외·장전 봉은 버린다."""
    cont: list[BarT] = []
    auction = None
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        rd = csv.reader(fh)
        header = next(rd, None)
        if not header:
            return cont, None
        ix = {h.strip(): i for i, h in enumerate(header)}
        it = ix.get("time")
        its = ix.get("ts")
        io_, ih, il, ic, iv = ix["open"], ix["high"], ix["low"], ix["close"], ix["volume"]
        icv = ix.get("cum_value")
        prev_cum = 0
        last_t = ""
        for r in rd:
            if not r:
                continue
            raw = r[it] if it is not None else r[its][11:]
            t = raw[:5]
            value = None
            if icv is not None and r[icv] not in ("", None):
                cum = int(float(r[icv]))
                value = float(max(0, cum - prev_cum))
                prev_cum = cum
            s = session_of(t)
            if s not in ("CONTINUOUS", "CLOSE_AUCTION"):
                continue
            b = (t, int(float(r[io_])), int(float(r[ih])), int(float(r[il])), int(float(r[ic])), int(float(r[iv])), value)
            if s == "CONTINUOUS":
                if t <= last_t:            # 중복·역순 봉은 버림(원천 이상)
                    continue
                last_t = t
                cont.append(b)
            else:
                auction = b
    return cont, auction


@dataclass
class DaySummary:
    open: int | None          # 09:00 봉 시가 (09:00 봉 없으면 None)
    close: int                # 장 마감 종가(동시호가 봉, 없으면 마지막 연속매매 봉)
    value: float              # 하루 거래대금 (cum_value 없으면 종가×거래량 합)
    v15: float                # 09:00~09:14 거래대금 (RVOL15 분자)
    n: int


def _bar_val(b: BarT) -> float:
    return b[6] if b[6] is not None else float(b[4] * b[5])


def summarize(cont: list[BarT], auction: BarT | None) -> DaySummary | None:
    if not cont:
        return None
    first = cont[0]
    op = first[1] if first[0] == "09:00" else None
    close = auction[4] if auction else cont[-1][4]
    value = sum(_bar_val(b) for b in cont) + (_bar_val(auction) if auction else 0.0)
    v15 = sum(_bar_val(b) for b in cont if b[0] < "09:15")
    return DaySummary(op, close, value, v15, len(cont))


def _scan_day(args) -> tuple[str, dict]:
    ddir, = args
    out = {}
    for f in sorted(Path(ddir).glob("*.csv.gz")):
        sym = f.name[:-7]
        try:
            cont, auc = read_day_file(f)
        except Exception as e:  # noqa: BLE001 — 파일 하나 이상으로 전체 중단하지 않음, 사유 기록
            out[sym] = ("ERROR", repr(e)[:200])
            continue
        s = summarize(cont, auc)
        if s is not None:
            out[sym] = s
    return Path(ddir).name.split("=", 1)[1], out


def _load_bars(args) -> tuple[str, dict]:
    ddir, syms = args
    out = {}
    for s in syms:
        f = Path(ddir) / f"{s}.csv.gz"
        if f.exists():
            cont, _ = read_day_file(f)
            out[s] = cont
    return Path(ddir).name.split("=", 1)[1], out


# ---------------------------------------------------------------- 구성종목(시장 구분)
_CODE = re.compile(r"^[0-9A-Z]{6}$")


def read_codes(path: Path) -> set[str]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"인코딩을 읽을 수 없습니다: {path}")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return set()
    col = None
    for i, h in enumerate(rows[0]):
        if "종목코드" in h or h.strip().lower() in ("code", "symbol", "isu_srt_cd", "단축코드"):
            col = i
            break
    out = set()
    for r in rows[1:] if col is not None else rows:
        cells = [r[col]] if col is not None and col < len(r) else r
        for c in cells:
            c = c.strip().strip('"').zfill(6) if c.strip().isdigit() else c.strip()
            if _CODE.match(c):
                out.add(c)
                break
    return out


def is_common_stock(sym: str) -> bool:
    """보통주: 6자리 숫자이고 끝자리 0 (우선주 5·7·9·K 등 제외). 지수 대용 ETF 제외."""
    return sym.isdigit() and sym.endswith("0") and sym not in INDEX_PROXIES


# ---------------------------------------------------------------- 준비 결과
@dataclass
class Pick:
    symbol: str
    rvol: float
    gap: float
    prev_close: int
    market: str        # K200 | KQ150 | OTHER


@dataclass
class Prepared:
    data_root: str
    data_hash: str
    days: list[str]                                  # 전체 거래일(정렬)
    picks: dict[str, list[Pick]]                     # 날짜 → 관심 종목(RVOL 내림차순)
    bars: dict[str, dict[str, list[BarT]]]           # 날짜 → 종목 → CONTINUOUS 봉
    index_bars: dict[str, dict[str, list[BarT]]]     # 날짜 → {069500, 229200} 봉
    closes: dict[str, dict[str, int]]                # 날짜 → 종목 → 종가 (국면·벤치마크 보조)
    markets: dict[str, str]
    n_symbols: int
    excl: dict[str, int] = field(default_factory=dict)       # 제외 사유별 종목·일 수(전체 합)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    eligible_counts: dict[str, int] = field(default_factory=dict)  # 날짜 → 갭·RVOL 전 기본 후보 수
    picks_v4: dict[str, list[Pick]] = field(default_factory=dict)  # V4 축소 유니버스(PAPER_D_START §1.1)


def minute_root(data_root: Path) -> Path:
    return data_root / "clean" / "minute_kr"


def day_dirs(data_root: Path) -> list[Path]:
    base = minute_root(data_root)
    if not base.exists():
        raise FileNotFoundError(f"분봉 폴더가 없습니다: {base}")
    out = []
    for d in sorted(base.glob("date=*")):
        if d.is_dir() and not (d / "_HOLIDAY").exists() and any(d.glob("*.csv.gz")):
            out.append(d)
    return out


def data_fingerprint(data_root: Path, dirs: list[Path], extra: list[Path]) -> str:
    h = hashlib.sha256(PREP_VERSION.encode())
    for d in dirs:
        for e in sorted(os.scandir(d), key=lambda e: e.name):
            if e.name.endswith(".csv.gz"):
                h.update(f"{d.name}/{e.name}:{e.stat().st_size};".encode())
    for p in extra:
        if p.exists():
            h.update(p.name.encode() + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def select_interest(days: list[str], summ: dict[str, dict], markets: dict[str, str]) -> tuple[dict, dict, dict, dict]:
    """반환: (기본 관심 목록, 제외 사유, 기본 후보 수, V4 축소 유니버스 관심 목록)."""
    """D_COMMON §2 관심 종목. 당일 09:15 시점에 알 수 있는 값만 씀(시가·09:00~09:14 거래대금·전일까지 이력)."""
    picks: dict[str, list[Pick]] = {}
    picks_v4: dict[str, list[Pick]] = {}
    excl: dict[str, int] = {}
    elig: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for i, d in enumerate(days):
        for s in summ[d]:
            first_seen.setdefault(s, i)
    hist_v15: dict[str, list] = {}
    hist_val: dict[str, list] = {}
    last_close: dict[str, int] = {}

    def bump(k):
        excl[k] = excl.get(k, 0) + 1

    for i, d in enumerate(days):
        today = summ[d]
        cands = []
        elig_rows = []          # (전일 거래대금, 종목, Pick 또는 None) — V4 축소 유니버스용
        n_elig = 0
        for s, sm in today.items():
            if not isinstance(sm, DaySummary) or not is_common_stock(s):
                continue
            pc = last_close.get(s)
            hv = hist_v15.get(s, [])[-RVOL_LOOKBACK:]
            hval = hist_val.get(s, [])[-RVOL_LOOKBACK:]
            obs = [x for x in hv if x is not None]
            if pc is None or len(obs) < RVOL_MIN_OBS:
                bump("WARMUP_HISTORY")
                continue
            if pc < MIN_PRICE:
                bump("PRICE_LT_2000")
                continue
            if first_seen[s] > 0 and i - first_seen[s] < LISTING_MIN_DAYS:
                bump("LISTED_LT_60D")
                continue
            vals = [x for x in hval if x is not None]
            if sum(vals) / RVOL_LOOKBACK < MIN_ADV20:      # 빠진 날은 0 으로 봄(보수적)
                bump("ADV20_LT_5B")
                continue
            n_elig += 1
            prev_value = hval[-1] if hval and hval[-1] is not None else 0.0
            pick = None
            if sm.open is None:
                bump("NO_0900_BAR")
            else:
                gap = sm.open / pc - 1
                base = sum(obs) / len(obs)
                rvol = sm.v15 / base if base > 0 else 0.0
                if not (GAP_MIN <= gap <= GAP_MAX):
                    bump("GAP_OUT_OF_RANGE")
                elif rvol < RVOL_MIN:
                    bump("RVOL15_LT_2")
                else:
                    pick = Pick(s, rvol, gap, pc, markets.get(s, "OTHER"))
                    cands.append(pick)
            elig_rows.append((prev_value, s, pick))
        elig_rows.sort(key=lambda x: (-x[0], x[1]))
        v4 = sorted((x[2] for x in elig_rows[:V4_WATCH] if x[2] is not None), key=lambda p: (-p.rvol, p.symbol))
        picks_v4[d] = v4[:TOP_N]
        cands.sort(key=lambda p: (-p.rvol, p.symbol))
        if len(cands) > TOP_N:
            excl["RANK_GT_15"] = excl.get("RANK_GT_15", 0) + len(cands) - TOP_N
        picks[d] = cands[:TOP_N]
        elig[d] = n_elig
        # 오늘 값을 이력에 추가 (다음 날부터 사용)
        for s in set(hist_v15) | set(today):
            sm = today.get(s)
            ok = isinstance(sm, DaySummary)
            hist_v15.setdefault(s, []).append(sm.v15 if ok else None)
            hist_val.setdefault(s, []).append(sm.value if ok else None)
            if len(hist_v15[s]) > RVOL_LOOKBACK:
                hist_v15[s] = hist_v15[s][-RVOL_LOOKBACK:]
                hist_val[s] = hist_val[s][-RVOL_LOOKBACK:]
            if ok:
                last_close[s] = sm.close
    return picks, excl, elig, picks_v4


def prepare(data_root: Path, workers: int = 0, cache: bool = True, log=print,
            constituents: Path | None = None) -> Prepared:
    data_root = Path(data_root).expanduser()
    dirs = day_dirs(data_root)
    if not dirs:
        raise FileNotFoundError(f"분봉 날짜 폴더가 없습니다: {minute_root(data_root)}")
    cdir = constituents or (data_root / "constituents")
    k200_p, kq_p = cdir / "kospi200.csv", cdir / "kosdaq150.csv"
    fp = data_fingerprint(data_root, dirs, [k200_p, kq_p])
    cache_dir = data_root / "cache" / "minute_bt"
    cache_f = cache_dir / f"prepared_{fp}.pkl"
    if cache and cache_f.exists():
        log(f"[준비] 캐시 사용: {cache_f}")
        with cache_f.open("rb") as fh:
            prep = pickle.load(fh)
        prep.__dict__["cache_path"] = str(cache_f)
        return prep

    warnings: list[str] = []
    markets: dict[str, str] = {}
    if k200_p.exists():
        for s in read_codes(k200_p):
            markets[s] = "K200"
    else:
        warnings.append(f"KOSPI200 구성종목 파일 없음({k200_p}) → 전 종목을 '그 밖'(슬리피지 높은 쪽)으로 처리")
    if kq_p.exists():
        for s in read_codes(kq_p):
            markets.setdefault(s, "KQ150")
    else:
        warnings.append(f"KOSDAQ150 구성종목 파일 없음({kq_p}) → 시장 구분 일부 불가, R11은 두 시장 중 나쁜 쪽 적용")

    workers = workers or min(8, os.cpu_count() or 1)
    log(f"[준비 A] {len(dirs)}거래일 요약 읽기 (작업자 {workers}) …")
    summ: dict[str, dict] = {}
    errors: list[str] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for k, (d, out) in enumerate(ex.map(_scan_day, [(str(x),) for x in dirs], chunksize=4), 1):
            for s, v in list(out.items()):
                if isinstance(v, tuple):
                    errors.append(f"{d} {s}: {v[1]}")
                    del out[s]
            summ[d] = out
            if k % 20 == 0:
                log(f"  {k}/{len(dirs)} ({d})")
    days = sorted(summ)
    all_syms = sorted({s for d in days for s in summ[d]})
    log(f"[준비 B] 관심 종목 선정 (종목 {len(all_syms)}개)")
    picks, excl, elig, picks_v4 = select_interest(days, summ, markets)

    log("[준비 C] 관심 종목·지수 대용 분봉 읽기 …")
    want = [(str(minute_root(data_root) / f"date={d}"),
             sorted({p.symbol for p in picks[d] + picks_v4[d]} | {x for x in INDEX_PROXIES if x in summ[d]})) for d in days]
    bars: dict[str, dict] = {}
    index_bars: dict[str, dict] = {}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for d, out in ex.map(_load_bars, want, chunksize=8):
            index_bars[d] = {s: out.pop(s) for s in INDEX_PROXIES if s in out}
            bars[d] = out
    if not any(index_bars[d] for d in days):
        warnings.append("지수 대용 분봉(069500·229200)이 minute_kr 에 없음 → R11(당일 시장 급락 필터) 미적용")
    closes = {d: {s: sm.close for s, sm in summ[d].items()} for d in days}
    prep = Prepared(str(data_root), fp, days, picks, bars, index_bars, closes, markets, len(all_syms),
                    excl, warnings, errors[:200], elig, picks_v4)
    if errors:
        warnings.append(f"읽기 오류 파일 {len(errors)}개 (처음 200개는 meta 에 기록)")
    if cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_f.with_suffix(".tmp")
        with tmp.open("wb") as fh:
            pickle.dump(prep, fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(cache_f)
        prep.__dict__["cache_path"] = str(cache_f)
        log(f"[준비] 캐시 저장: {cache_f}")
    return prep
