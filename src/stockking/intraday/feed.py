"""KIS 실시간 체결가(H0STCNT0) 수신 → 1분봉 재집계 → 기록 (P0 '기록만', 주문 없음).

저장(자료팀 DATA_DICTIONARY v0.3·STORAGE 와 같은 루트·형식, 자료팀 폴더와 분리):
  <data_root>/raw/kis_ws_kr/date=YYYY-MM-DD/<배치>.jsonl.gz       수신 원문·연결/해제·구독 응답 (append-only, 키 없음)
  <data_root>/clean/minute_kr_rt/date=YYYY-MM-DD/<종목>.csv.gz     date,symbol,time,open,high,low,close,volume,cum_value
  <data_root>/reports/ws_subscribe_limit_YYYYMMDD.json             구독 상한 실측(1→20→41→42)

분봉 규칙(자료팀 확정): time = 구간 시작(HH:MM:00). CONTINUOUS 09:00~15:20 미만은 분 단위,
CLOSE_AUCTION 15:20~15:40 미만 체결은 한 행으로 모아 REST 관측 표기 15:32:00 으로 기록. 09:00 전·15:40 이후는 원문에만 남김.
끊긴 분은 채우지 않는다(대조 도구가 'rt 누락'으로 잡음).
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
PAPER_WS_URI = "ws://ops.koreainvestment.com:31000"
_LIVE_WS_MARKERS = (":21000",)          # 실전 웹소켓 — 코드에서 거부 목록으로만 사용
TR_TRADE = "H0STCNT0"                   # 국내주식 실시간 체결가
FIELDS = ["date", "symbol", "time", "open", "high", "low", "close", "volume", "cum_value", "missed_volume", "incomplete", "volume_received"]
# 기준 하나(자료팀 12/4 합의): volume 은 최종값 — 로더는 더하지 않는다. volume_received = 받은 체결 합(= volume − missed_volume).
# volume: 누적거래량(ACML_VOL) 차분 기준 = 받은 체결량 + missed_volume (자료팀 12/3 권고 ①, REST 와 99.7% 일치)
# missed_volume: 누적거래량(ACML_VOL) 증가분 − 받은 체결량 합 → 받지 못한 체결량(12/3 대조의 'rt 적음' 진단·보정용)
# incomplete: 1 = 끊김 구간에 걸친 분이거나 missed_volume>0 → REST 보충 대상(자료팀 제안 ①)
STALE_RECONNECT_SEC = 90                 # 시세·PINGPONG 모두 없으면 재접속
MAX_SYMBOLS = 40                         # 구독 상한 실측 전 보수적 제한(체결가만)
GAP_LEAD_MINUTES = 1                     # 끊김 표시를 끊긴 분 1분 전부터(전송 중 유실분)
HOURLY_CUT_WINDOW_SEC = 10               # 정각 서버 정리로 보는 범위(:00:00~:00:10)
CLOSE_AUCTION_LABEL = "15:32:00"
# H0STCNT0 필드 위치(KIS 실시간 체결가): 0 종목, 1 체결시각 HHMMSS, 2 현재가, 12 체결량, 13 누적거래량, 14 누적거래대금
F_SYMBOL, F_TIME, F_PRICE, F_OPEN, F_VOL, F_ACC_VOL, F_ACC_VALUE = 0, 1, 2, 7, 12, 13, 14


def data_root() -> Path:
    return Path(os.environ.get("STOCKKING_DATA_ROOT") or os.environ.get("STOCKKING_DATA_DIR")
                or Path.home() / "stockking-data")


def assert_paper_ws(uri: str) -> None:
    if uri != PAPER_WS_URI or any(m in uri for m in _LIVE_WS_MARKERS):
        raise PermissionError(f"모의 웹소켓({PAPER_WS_URI})만 허용합니다 — 실전 시세 접속은 2단계 승인 범위")


def subscribe_message(approval_key: str, symbol: str, subscribe: bool = True, tr_id: str = TR_TRADE) -> str:
    return json.dumps({"header": {"approval_key": approval_key, "custtype": "P", "tr_type": "1" if subscribe else "2",
                                  "content-type": "utf-8"},
                       "body": {"input": {"tr_id": tr_id, "tr_key": symbol}}})


@dataclass(frozen=True)
class Tick:
    symbol: str
    hhmmss: str
    price: int
    volume: int
    acc_value: int | None
    acc_vol: int | None = None             # 누적 거래량(ACML_VOL) — 체결 누락 감지용
    day_open: int | None = None            # 당일 시가(STCK_OPRC) — 시가 단일가 체결을 못 받았을 때 09:00 봉 시가 보정


def parse_message(msg: str) -> tuple[str, list[Tick] | dict]:
    """('data', [Tick…]) | ('pingpong', 원문 dict) | ('control', dict) | ('other', {})."""
    if msg and msg[0] in "01" and "|" in msg:
        parts = msg.split("|", 3)
        if len(parts) < 4 or parts[1] != TR_TRADE or parts[0] != "0":   # 암호화(1)·다른 TR 은 P0 대상 아님
            return "other", {}
        n = max(1, int(parts[2] or 1))
        vals = parts[3].split("^")
        per = len(vals) // n
        ticks = []
        for i in range(n):
            f = vals[i * per:(i + 1) * per]
            try:
                acc = f[F_ACC_VALUE].strip() if len(f) > F_ACC_VALUE else ""
                av = f[F_ACC_VOL].strip() if len(f) > F_ACC_VOL else ""
                op = f[F_OPEN].strip() if len(f) > F_OPEN else ""
                ticks.append(Tick(f[F_SYMBOL], f[F_TIME], int(f[F_PRICE]), int(f[F_VOL]), int(acc) if acc else None,
                                  int(av) if av else None, int(op) if op and int(op) > 0 else None))
            except (IndexError, ValueError):
                continue
        return "data", ticks
    try:
        d = json.loads(msg)
    except (TypeError, ValueError):
        return "other", {}
    if (d.get("header") or {}).get("tr_id") == "PINGPONG":
        return "pingpong", d
    return "control", d


def session_of(hhmmss: str) -> str:
    """자료팀 로더(minute_loader)와 같은 경계."""
    hm = hhmmss[:4]
    if hm < "0900":
        return "PRE_OPEN"
    if hm < "1520":
        return "CONTINUOUS"
    if hm < "1540":
        return "CLOSE_AUCTION"
    return "AFTER_HOURS"


@dataclass
class Bar:
    open: int
    high: int
    low: int
    close: int
    volume: int
    cum_value: int | None
    missed_volume: int = 0


@dataclass
class BarBuilder:
    """종목·분(구간 시작) → Bar. 틱이 없는 분은 만들지 않는다."""
    day: str                                             # YYYY-MM-DD
    bars: dict[str, dict[str, Bar]] = field(default_factory=dict)
    last_acc: dict[str, int] = field(default_factory=dict)         # 종목별 직전 누적거래량
    open_base: dict[str, tuple[str, int, int]] = field(default_factory=dict)   # 첫 체결 (시각, 체결량, 누적) — 09:00 시가 확인용
    incomplete: set[str] = field(default_factory=set)             # 끊김에 걸친 분(HH:MM:00, 전 종목)
    bars_seen_open: set[str] = field(default_factory=set)
    incomplete_sym: set[tuple[str, str]] = field(default_factory=set)   # (종목, 분) — 첫 체결 전 누적이 앞선 봉

    def mark_incomplete(self, hhmmss: str) -> None:
        if session_of(hhmmss) == "CONTINUOUS":
            self.incomplete.add(f"{hhmmss[:2]}:{hhmmss[2:4]}:00")
        elif session_of(hhmmss) == "CLOSE_AUCTION":
            self.incomplete.add(CLOSE_AUCTION_LABEL)

    def add(self, t: Tick) -> str | None:
        sess = session_of(t.hhmmss)
        if sess == "CONTINUOUS":
            label = f"{t.hhmmss[:2]}:{t.hhmmss[2:4]}:00"
        elif sess == "CLOSE_AUCTION":
            label = CLOSE_AUCTION_LABEL
        else:
            return None
        missed = 0
        if t.acc_vol is not None:
            prev = self.last_acc.get(t.symbol)
            if prev is None:
                # 첫 체결 전 누적분은 장전 시간외일 수도, 못 받은 시가 단일가 체결일 수도 있어 누락량으로 세지 않고 봉만 incomplete 표시
                self.open_base[t.symbol] = (t.hhmmss, t.volume, t.acc_vol)
                if t.acc_vol > t.volume:
                    self.incomplete_sym.add((t.symbol, label))
            elif t.acc_vol > prev:
                missed = max(0, t.acc_vol - prev - t.volume)
            if prev is None or t.acc_vol > prev:
                self.last_acc[t.symbol] = t.acc_vol
        b = self.bars.setdefault(t.symbol, {}).get(label)
        if b is None:
            o = t.price
            if label == "09:00:00" and t.day_open and t.symbol not in self.bars_seen_open:
                o = t.day_open                     # 12/3: 000660·055550·051910 시가 단일가 체결 미수신 → 당일 시가로 봉 시가
            self.bars_seen_open.add(t.symbol)
            self.bars[t.symbol][label] = Bar(o, max(o, t.price), min(o, t.price), t.price, t.volume, t.acc_value, missed)
        else:
            b.missed_volume += missed
            b.high, b.low, b.close = max(b.high, t.price), min(b.low, t.price), t.price
            b.volume += t.volume
            if t.acc_value is not None:
                b.cum_value = t.acc_value
        return label

    def rows(self, symbol: str) -> list[dict]:
        return [{"date": self.day, "symbol": symbol, "time": k, "open": b.open, "high": b.high, "low": b.low,
                 "close": b.close, "volume": b.volume + b.missed_volume, "cum_value": "" if b.cum_value is None else b.cum_value,
                 "missed_volume": b.missed_volume,
                 "volume_received": b.volume,
                 "incomplete": int(b.missed_volume > 0 or k in self.incomplete or (symbol, k) in self.incomplete_sym)}
                for k, b in sorted(self.bars.get(symbol, {}).items())]


def write_csv_gz(path: Path, rows: list[dict]) -> None:
    """원자적 교체(쓰다가 끊겨도 이전 파일 유지)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
    os.replace(tmp, path)


class RawLog:
    def __init__(self, root: Path, day: str) -> None:
        self.path = root / "raw" / "kis_ws_kr" / f"date={day}" / f"{datetime.now(KST):%Y%m%dT%H%M%S}.jsonl.gz"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = gzip.open(self.path, "at", encoding="utf-8")

    def write(self, kind: str, **data) -> None:
        self._fh.write(json.dumps({"ts": datetime.now(KST).isoformat(timespec="milliseconds"), "kind": kind, **data},
                                  ensure_ascii=False) + "\n")

    def flush(self) -> None:
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def is_hourly_server_cut(hhmmss: str) -> bool:
    """12/3 실측: KIS 서버가 매시 정각(:00:01~:00:02)에 연결을 정리한다(7/7건). 정각 10초 안의 끊김을 이 유형으로 본다."""
    return hhmmss[3:5] == "00" and int(hhmmss[6:8]) <= HOURLY_CUT_WINDOW_SEC


@dataclass
class RecorderStats:
    ticks: int = 0
    connects: int = 0
    disconnects: int = 0
    subscribe_ok: list[str] = field(default_factory=list)
    subscribe_fail: dict[str, str] = field(default_factory=dict)
    last_tick_at: float = 0.0
    down_seconds: float = 0.0          # 끊긴 뒤 재구독까지 누적(초)
    disconnect_at: list[str] = field(default_factory=list)   # 끊긴 시각 HH:MM:SS (보충 대상 분 산출용)

    @property
    def hourly_disconnects(self) -> int:
        return sum(1 for t in self.disconnect_at if is_hourly_server_cut(t))


class Recorder:
    """웹소켓 수신 → 원문·분봉 기록. 끊기면 1→2→4…→30초 백오프로 재접속·재구독(주문 없음)."""

    def __init__(self, approval_key, symbols: list[str], connect, root: Path | None = None,
                 now=lambda: datetime.now(KST), sleep=time.sleep, uri: str = PAPER_WS_URI, log=print) -> None:
        assert_paper_ws(uri)
        if len(symbols) > MAX_SYMBOLS:
            raise ValueError(f"감시 종목 {len(symbols)}개 > 상한 {MAX_SYMBOLS}개(구독 상한 실측 전 제한)")
        self._key, self.symbols, self._connect, self._uri = approval_key, list(symbols), connect, uri
        self._now, self._sleep, self._log = now, sleep, log
        self.root = root or data_root()
        self.day = self._now().date().isoformat()
        self.bars = BarBuilder(self.day)
        self.raw = RawLog(self.root, self.day)
        self.stats = RecorderStats()
        self._dirty: set[str] = set()
        self._last_flush = 0.0
        # 장중 러너(D-064)가 같은 웹소켓을 쓰도록: 체결마다 on_tick(t), 수신 루프마다 on_loop(). 예외는 기록을 멈추지 않는다
        self.on_tick = None
        self.on_loop = None
        self.hook_errors = 0

    def _hook(self, fn, *args) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as e:                      # noqa: BLE001 — 기록은 계속, 러너가 자체 fail-closed
            self.hook_errors += 1
            self.raw.write("hook_error", error=repr(e)[:300])
            self._log(f"  러너 오류(기록은 계속): {e!r}")

    def _subscribe_all(self, ws) -> None:
        for s in self.symbols:
            ws.send(subscribe_message(self._key.reveal(), s))   # 보내는 메시지(키 포함)는 기록하지 않음

    def _handle(self, ws, msg: str) -> None:
        kind, payload = parse_message(msg)
        if kind == "data":
            for t in payload:
                self.stats.ticks += 1
                self.stats.last_tick_at = time.monotonic()
                if self.bars.add(t):
                    self._dirty.add(t.symbol)
                self._hook(self.on_tick, t)
            self.raw.write("data", msg=msg)
        elif kind == "pingpong":
            ws.send(msg)                                          # KIS PINGPONG 은 그대로 돌려줘야 연결 유지
            self.raw.write("pingpong")                            # 끊김 진단용(직전 PINGPONG 이후 경과)
        elif kind == "control":
            h, b = payload.get("header") or {}, payload.get("body") or {}
            sym, ok = h.get("tr_key", ""), str(b.get("rt_cd", "")) == "0"
            (self.stats.subscribe_ok.append(sym) if ok else self.stats.subscribe_fail.__setitem__(sym, b.get("msg1", "")))
            self.raw.write("control", tr_id=h.get("tr_id"), tr_key=sym, rt_cd=b.get("rt_cd"), msg_cd=b.get("msg_cd"),
                           msg1=b.get("msg1"))
        else:
            self.raw.write("other", msg=msg[:500])

    def _mark_gap(self, start, end) -> None:
        """끊긴 시각 ~ 재구독 시각에 걸친 모든 분을 incomplete 로 표시(전 종목)."""
        # 12/4 실측: 끊기기 직전 분(09:28·09:31) 체결도 전송 중 유실 → 직전 분부터 표시
        t = start.replace(second=0, microsecond=0) - timedelta(minutes=GAP_LEAD_MINUTES)
        while t <= end:
            self.bars.mark_incomplete(t.strftime("%H%M%S"))
            t += timedelta(minutes=1)

    def flush(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._last_flush < 10:
            return
        for s in sorted(self._dirty):
            write_csv_gz(self.root / "clean" / "minute_kr_rt" / f"date={self.day}" / f"{s}.csv.gz", self.bars.rows(s))
        self._dirty.clear()
        self.raw.flush()
        self._last_flush = time.monotonic()

    def run(self, until_hhmm: str = "1540", max_backoff: float = 30.0) -> RecorderStats:
        from .ws import WsClosed
        backoff = 1.0
        down_since: float | None = None
        self.bars.mark_incomplete(self._now().strftime("%H%M%S"))   # 장중에 시작하면 시작 분은 부분 봉(자료팀 12/4 요청)
        try:
            while self._now().strftime("%H%M") < until_hhmm:
                try:
                    ws = self._connect(self._uri)
                except WsClosed as e:
                    self.raw.write("connect_fail", error=str(e)[:300])
                    self._log(f"  접속 실패: {e} — {backoff:.0f}초 뒤 재시도")
                    self._hook(self.on_loop)                     # 시세가 끊겨도 러너의 청산·마감 처리는 계속
                    self._sleep(backoff)
                    backoff = min(backoff * 2, max_backoff)
                    continue
                self.stats.connects += 1
                self.raw.write("connect", symbols=len(self.symbols))
                try:
                    self._subscribe_all(ws)
                    if down_since is not None:
                        self.stats.down_seconds += time.monotonic() - down_since
                        down_since = None
                        self._mark_gap(down_wall, self._now())
                    backoff = 1.0
                    last_msg = time.monotonic()
                    while self._now().strftime("%H%M") < until_hhmm:
                        msg = ws.recv(timeout=1.0)
                        if msg is not None:
                            last_msg = time.monotonic()
                            self._handle(ws, msg)
                        self._hook(self.on_loop)
                        if msg is None and time.monotonic() - last_msg > STALE_RECONNECT_SEC:
                            # PINGPONG 조차 없음 → 죽은 연결로 보고 재접속 (장중 DATA_STALE 판정은 러너 단계에서 별도)
                            raise WsClosed(f"{STALE_RECONNECT_SEC}초 동안 수신 없음")
                        self.flush()
                except WsClosed as e:
                    self.stats.disconnects += 1
                    self.stats.disconnect_at.append(self._now().strftime("%H:%M:%S"))
                    down_since = time.monotonic()
                    down_wall = self._now()
                    self.raw.write("disconnect", error=str(e)[:300])
                    self._log(f"  연결 끊김: {e} — {backoff:.0f}초 뒤 재접속(끊긴 분은 채우지 않음)")
                    self._hook(self.on_loop)
                    self._sleep(backoff)
                    backoff = min(backoff * 2, max_backoff)
                finally:
                    ws.close()
        finally:
            self.flush(force=True)
            self.raw.write("stop", ticks=self.stats.ticks, connects=self.stats.connects,
                           disconnects=self.stats.disconnects)
            self.raw.close()
        return self.stats


def measure_subscribe_limit(approval_key, symbols: list[str], connect, root: Path | None = None,
                            steps=(1, 20, 41, 42), wait_sec: float = 3.0, uri: str = PAPER_WS_URI) -> dict:
    """구독 상한 실측(자료팀 요청): 새 연결에서 단계별로 구독을 늘리며 응답·수신 여부를 기록. 주문 없음."""
    from .ws import WsClosed
    assert_paper_ws(uri)
    out = {"date": datetime.now(KST).date().isoformat(), "tr_id": TR_TRADE, "steps": []}
    for n in steps:
        if n > len(symbols):
            out["steps"].append({"n": n, "skipped": f"종목 {len(symbols)}개뿐"})
            continue
        res = {"n": n, "ok": 0, "fail": {}, "data_symbols": 0, "error": ""}
        seen: set[str] = set()
        try:
            ws = connect(uri)
            try:
                for s in symbols[:n]:
                    ws.send(subscribe_message(approval_key.reveal(), s))
                end = time.monotonic() + wait_sec
                while time.monotonic() < end:
                    msg = ws.recv(timeout=0.5)
                    if msg is None:
                        continue
                    kind, p = parse_message(msg)
                    if kind == "pingpong":
                        ws.send(msg)
                    elif kind == "data":
                        seen.update(t.symbol for t in p)
                    elif kind == "control":
                        b = p.get("body") or {}
                        if str(b.get("rt_cd", "")) == "0":
                            res["ok"] += 1
                        else:
                            res["fail"][(p.get("header") or {}).get("tr_key", "?")] = f"{b.get('msg_cd')} {b.get('msg1')}"
            finally:
                ws.close()
        except WsClosed as e:
            res["error"] = str(e)[:300]
        res["data_symbols"] = len(seen)
        out["steps"].append(res)
    path = (root or data_root()) / "reports" / f"ws_subscribe_limit_{out['date'].replace('-', '')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    out["path"] = str(path)
    return out
