"""P0 실시간 시세 '기록만' (D-054·D-057): 파싱, 분봉(구간 시작·동시호가·끊긴 분), 재접속, 기록 형식, 구독 상한 실측."""
import ast
import csv
import gzip
import json
from datetime import datetime
from pathlib import Path

import pytest

from stockking.broker.kis import KisPaperClient, KisPaperCredentials
from stockking.config import Secret
from stockking.intraday import feed
from stockking.intraday.ws import WsClosed

ROOT = Path(__file__).resolve().parents[1]
KEY = Secret("APPROVAL-KEY-SECRET")


def tick_msg(sym, hhmmss, price, vol, acc_value="", n=1, extra=None, acc_vol=0):
    """H0STCNT0 형식: 0|TR|건수|필드^필드… (46칸 중 앞 15칸만 의미, 나머지 0)."""
    def rec(s, t, p, v, a):
        f = ["0"] * 46
        f[0], f[1], f[2], f[12], f[13], f[14] = s, t, str(p), str(v), str(acc_vol), str(a)
        return f
    recs = [rec(sym, hhmmss, price, vol, acc_value)] + (extra or [])
    return f"0|H0STCNT0|{n:03d}|" + "^".join(x for r in recs for x in r)


def test_parse_message_kinds():
    k, ticks = feed.parse_message(tick_msg("005930", "090001", 182500, 10, 1_000_000))
    assert k == "data" and ticks == [feed.Tick("005930", "090001", 182500, 10, 1_000_000, 0)]
    two = ["000660", "090002", "100000"] + ["0"] * 9 + ["5", "0", ""] + ["0"] * 31
    k, ticks = feed.parse_message(tick_msg("005930", "090001", 182500, 10, n=2, extra=[two]))
    assert [t.symbol for t in ticks] == ["005930", "000660"] and ticks[1].acc_value is None
    assert feed.parse_message('{"header":{"tr_id":"PINGPONG","datetime":"20261203090000"}}')[0] == "pingpong"
    assert feed.parse_message('{"header":{"tr_id":"H0STCNT0","tr_key":"005930"},"body":{"rt_cd":"0"}}')[0] == "control"
    assert feed.parse_message("1|H0STCNI9|001|암호문")[0] == "other"     # 암호화 체결통보는 P0 대상 아님


def test_bar_builder_interval_start_auction_and_gaps():
    b = feed.BarBuilder("2026-12-03")
    for t in [("085959", 100, 1), ("090000", 182500, 10), ("090030", 183000, 5), ("090059", 182000, 2),
              ("090200", 182100, 1),                                   # 09:01 은 체결 없음 → 봉 없음
              ("151959", 190000, 3), ("153000", 191700, 100), ("160000", 191000, 9)]:
        b.add(feed.Tick("005930", t[0], t[1], t[2], 7))
    rows = b.rows("005930")
    assert [r["time"] for r in rows] == ["09:00:00", "09:02:00", "15:19:00", "15:32:00"]
    assert rows[0] | {} == {"date": "2026-12-03", "symbol": "005930", "time": "09:00:00", "open": 182500,
                           "high": 183000, "low": 182000, "close": 182000, "volume": 17, "cum_value": 7,
                           "missed_volume": 0, "incomplete": 0, "volume_received": 17}
    assert rows[-1]["close"] == 191700 and rows[-1]["volume"] == 100   # 동시호가 1행(15:32:00), 시간외 제외
    assert [feed.session_of(x) for x in ("085959", "090000", "151959", "152000", "153959", "154000")] == \
        ["PRE_OPEN", "CONTINUOUS", "CONTINUOUS", "CLOSE_AUCTION", "CLOSE_AUCTION", "AFTER_HOURS"]


class Clock:
    def __init__(self, hhmm="0900"):
        self.t = datetime(2026, 12, 3, int(hhmm[:2]), int(hhmm[2:]), tzinfo=feed.KST)

    def __call__(self):
        return self.t


class FakeWs:
    """스크립트대로 메시지를 돌려주고, 'CLOSE' 를 만나면 끊김. 매 recv 마다 시계 1분 진행."""
    def __init__(self, script, clock, sent):
        self.script, self.clock, self.sent = list(script), clock, sent

    def send(self, text):
        self.sent.append(text)

    def recv(self, timeout):
        from datetime import timedelta
        self.clock.t += timedelta(minutes=1)
        if not self.script:
            return None
        m = self.script.pop(0)
        if m == "CLOSE":
            raise WsClosed("server closed")
        return m

    def close(self):
        pass


def test_recorder_reconnects_writes_files_and_never_logs_key(tmp_path):
    clock, sent, sleeps = Clock("0900"), [], []
    sessions = [
        ['{"header":{"tr_id":"H0STCNT0","tr_key":"005930"},"body":{"rt_cd":"0","msg_cd":"OPSP0000","msg1":"SUBSCRIBE SUCCESS"}}',
         tick_msg("005930", "090010", 182500, 10, 1000), '{"header":{"tr_id":"PINGPONG"}}', "CLOSE"],
        [tick_msg("005930", "090510", 183000, 3, 2000)],
    ]
    attempts = []

    def connect(uri):
        attempts.append(uri)
        if len(attempts) == 2:
            raise WsClosed("refused")                                # 재접속 첫 시도 실패 → 백오프
        return FakeWs(sessions.pop(0) if sessions else [], clock, sent)

    rec = feed.Recorder(KEY, ["005930"], connect, root=tmp_path, now=clock, sleep=sleeps.append)
    st = rec.run(until_hhmm="0912")
    assert st.connects == 2 and st.disconnects == 1 and st.ticks == 2 and sleeps[:2] == [1.0, 2.0]
    assert sum('"tr_type": "1"' in s and "005930" in s for s in sent) == 2   # 재접속 뒤 재구독
    assert '{"header":{"tr_id":"PINGPONG"}}' in sent                          # PINGPONG 되돌려 보냄
    f = tmp_path / "clean" / "minute_kr_rt" / "date=2026-12-03" / "005930.csv.gz"
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0]) == feed.FIELDS and [r["time"] for r in rows] == ["09:00:00", "09:05:00"]
    raw = gzip.open(rec.raw.path, "rt", encoding="utf-8").read()
    assert "APPROVAL-KEY-SECRET" not in raw and "APPROVAL-KEY-SECRET" not in f.read_bytes().decode("latin-1")
    kinds = [json.loads(x)["kind"] for x in raw.splitlines()]
    assert kinds[0] == "connect" and "disconnect" in kinds and "connect_fail" in kinds and kinds[-1] == "stop"
    assert st.subscribe_ok == ["005930"]


def test_recorder_refuses_live_ws_and_too_many_symbols(tmp_path):
    with pytest.raises(PermissionError):
        feed.Recorder(KEY, ["005930"], None, root=tmp_path, uri="ws://ops.koreainvestment.com:21000")
    with pytest.raises(ValueError, match="상한"):
        feed.Recorder(KEY, [f"{i:06d}" for i in range(41)], None, root=tmp_path)


def test_measure_subscribe_limit(tmp_path):
    def connect(uri):
        state = {"n": 0}

        class W:
            def send(self, text):
                state["n"] += 1
                d = json.loads(text)
                sym = d["body"]["input"]["tr_key"]
                ok = state["n"] <= 41
                self.q.append(json.dumps({"header": {"tr_id": "H0STCNT0", "tr_key": sym},
                                          "body": {"rt_cd": "0" if ok else "1", "msg_cd": "OPSP0000" if ok else "OPSP0008",
                                                   "msg1": "SUBSCRIBE SUCCESS" if ok else "MAX SUBSCRIBE OVER"}}))
            q = []

            def recv(self, timeout):
                return self.q.pop(0) if self.q else None

            def close(self):
                pass
        w = W()
        w.q = []
        return w
    syms = [f"{i:06d}" for i in range(42)]
    out = feed.measure_subscribe_limit(KEY, syms, connect, root=tmp_path, wait_sec=0.2)
    assert [(s["n"], s["ok"], len(s["fail"])) for s in out["steps"]] == [(1, 1, 0), (20, 20, 0), (41, 41, 0), (42, 41, 1)]
    assert "MAX SUBSCRIBE OVER" in next(iter(out["steps"][-1]["fail"].values()))
    assert Path(out["path"]).exists() and "APPROVAL-KEY-SECRET" not in Path(out["path"]).read_text(encoding="utf-8")


def test_approval_key_uses_paper_domain_and_secretkey_field():
    calls = []

    def transport(method, url, headers, body):
        calls.append((url, body))
        return {"approval_key": "AK"}
    c = KisPaperClient(KisPaperCredentials(Secret("k"), Secret("s"), "12345678", "01"), transport=transport,
                       token_cache=False)
    c.min_interval_sec = 0
    k = c.approval_key()
    assert k.reveal() == "AK" and repr(k) == "Secret(****)"
    assert calls[0][0].endswith("/oauth2/Approval") and "openapivts" in calls[0][0]
    assert calls[0][1] == {"grant_type": "client_credentials", "appkey": "k", "secretkey": "s"}


def test_websockets_imported_only_in_wrapper():
    bad = []
    for py in (ROOT / "src").rglob("*.py"):
        for n in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            if any(x == "websockets" or x.startswith("websockets.") for x in names) and py.name != "ws.py":
                bad.append(str(py.relative_to(ROOT)))
    assert bad == []


def test_ws_wrapper_round_trip_with_real_library():
    pytest.importorskip("websockets")
    import threading
    from websockets.sync.server import serve

    from stockking.intraday import ws as wsmod

    def handler(conn):
        for m in conn:
            conn.send(m)
    with serve(handler, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        c = wsmod.connect(f"ws://127.0.0.1:{port}")
        c.send('{"header":{"tr_id":"PINGPONG"}}')
        assert c.recv(timeout=2) == '{"header":{"tr_id":"PINGPONG"}}'
        assert c.recv(timeout=0.2) is None
        c.close()
        server.shutdown()
    with pytest.raises(WsClosed):
        wsmod.connect("ws://127.0.0.1:1")


def test_analyze_raw_reports_disconnect_pattern(tmp_path):
    import gzip as gz
    from stockking.ops.ws_record import analyze_raw
    p = tmp_path / "raw.jsonl.gz"
    rows = [("09:00:00", "connect"), ("09:00:01", "data"), ("09:00:20", "pingpong"), ("09:00:30", "data"),
            ("09:00:40", "disconnect"), ("09:00:41.5", "connect"), ("09:01:00", "data")]
    with gz.open(p, "wt", encoding="utf-8") as fh:
        for t, k in rows:
            fh.write(json.dumps({"ts": f"2026-12-03T{t}+09:00", "kind": k,
                                 **({"error": "no close frame received or sent"} if k == "disconnect" else {})}) + "\n")
    out = analyze_raw(p)
    assert out["disconnect_count"] == 1 and out["disconnect_total_sec"] == 1.5
    d = out["disconnects"][0]
    assert d["at"] == "09:00:40" and d["sec_since_data"] == 10.0 and d["sec_since_pingpong"] == 20.0
    assert d["reconnect_gap_sec"] == 1.5 and out["data_msgs_per_hour"] == {"09": 3}


def test_hourly_server_cuts_do_not_trip_stale_alert():
    """12/3: 7건 모두 매시 정각(:00:01~02) — 횟수 경보에서 빼고 누적 시간·보충 대상 분에는 넣는다."""
    from stockking.intraday.feed import is_hourly_server_cut
    from stockking.ops.ws_record import backfill_minutes, stale_alert
    cuts = ["09:00:02", "10:00:01", "11:00:01", "12:00:02", "13:00:02", "14:00:01", "15:00:01"]
    assert all(is_hourly_server_cut(t) for t in cuts)
    assert not is_hourly_server_cut("10:00:11") and not is_hourly_server_cut("10:30:01")
    assert stale_alert(cuts, 7.5) is False
    assert stale_alert(cuts, 61.0) is True                          # 누적 60초 초과는 유형과 무관하게 경보
    assert stale_alert(cuts + ["10:12:00", "11:40:00", "13:05:00"], 10.0) is True
    assert backfill_minutes(cuts[:2] + ["09:00:05"]) == ["08:59", "09:00", "09:59", "10:00"]


def test_missed_volume_from_cumulative_and_incomplete_minutes():
    """자료팀 12/3 대조: 불일치가 전부 'rt 적음' → 누적거래량(ACML_VOL) 증가분과 받은 체결량 차이로 누락을 센다."""
    b = feed.BarBuilder("2026-12-03")
    seq = [("090000", 50, 1050),    # 첫 체결: 이전 1000 은 장전 시간외 등 → 누락 아님
           ("090010", 10, 1060),
           ("090020", 5, 1080),     # 1060→1080 인데 5만 받음 → 15 누락
           ("090105", 7, 1087),
           ("090106", 3, 1087)]     # 누적이 그대로(순서 뒤바뀜 등) → 누락으로 세지 않음
    for t, v, acc in seq:
        b.add(feed.Tick("005930", t, 100, v, None, acc))
    b.mark_incomplete("100001")
    b.add(feed.Tick("005930", "100003", 100, 1, None, 1088))
    rows = {r["time"]: r for r in b.rows("005930")}
    assert rows["09:00:00"]["missed_volume"] == 15 and rows["09:00:00"]["incomplete"] == 1
    assert rows["09:00:00"]["volume"] == 50 + 10 + 5 + 15                      # 받은 65 + 누락 15 = 누적 차분
    assert rows["09:00:00"]["volume_received"] == 65
    assert rows["09:01:00"]["missed_volume"] == 0 and rows["09:01:00"]["incomplete"] == 0
    assert rows["10:00:00"]["incomplete"] == 1 and rows["10:00:00"]["missed_volume"] == 0
    assert b.open_base["005930"] == ("090000", 50, 1050)


def test_rebuild_from_raw(tmp_path):
    import gzip as gz
    from stockking.ops.ws_record import rebuild_from_raw
    p = tmp_path / "raw.jsonl.gz"
    rows = [("09:00:00.000", "connect", {}),
            ("09:00:00.500", "data", {"msg": tick_msg("005930", "090000", 100, 10, acc_vol=10, n=2,
                                                       extra=[["000660", "090000", "200"] + ["0"] * 9 + ["4", "4", ""] + ["0"] * 31])}),
            ("09:00:30.000", "data", {"msg": tick_msg("005930", "090030", 101, 2, acc_vol=20)}),     # 8 누락
            ("10:00:01.000", "disconnect", {"error": "no close frame"}),
            ("10:00:02.100", "connect", {}),
            ("10:00:05.000", "data", {"msg": tick_msg("005930", "100005", 102, 1, acc_vol=30)})]   # 9 누락
    with gz.open(p, "wt", encoding="utf-8") as fh:
        for t, k, extra in rows:
            fh.write(json.dumps({"ts": f"2026-12-03T{t}+09:00", "kind": k, **extra}) + "\n")
    out = rebuild_from_raw([p], tmp_path / "rb")
    assert out["data_msgs"] == 3 and out["ticks"] == 4 and out["missed_volume_total"] == 17
    assert out["incomplete_minutes"] == ["09:00", "09:59", "10:00"]   # 시작 분(09:00:00 시작) + 끊기기 직전 분부터          # 끊기기 직전 분부터(12/4 실측)
    s = out["symbols"]["005930"]
    assert s["missed_minutes"] == ["09:00", "10:00"] and s["first_tick"] == {"time": "090000", "vol": 10, "acc_vol": 10}
    assert (tmp_path / "rb" / "date=2026-12-03" / "005930.csv.gz").exists()


def test_missed_open_auction_uses_day_open_and_flags_bar():
    """12/3: 000660 첫 체결 32주인데 누적 58,383 → 시가 단일가 체결 미수신. 봉 시가는 STCK_OPRC, 봉은 incomplete."""
    b = feed.BarBuilder("2026-12-03")
    b.add(feed.Tick("000660", "090003", 201000, 32, None, 58_383, 200_000))
    b.add(feed.Tick("000660", "090010", 200500, 5, None, 58_388, 200_000))
    b.add(feed.Tick("005930", "090000", 100000, 400, None, 400, 100000))    # 정상 수신(첫 체결 = 누적)
    r = b.rows("000660")[0]
    assert (r["open"], r["high"], r["low"], r["close"]) == (200_000, 201_000, 200_000, 200_500)
    assert r["incomplete"] == 1 and r["missed_volume"] == 0
    assert b.rows("005930")[0]["incomplete"] == 0
    msg = tick_msg("000660", "090003", 201000, 32, acc_vol=58383)
    assert feed.parse_message(msg)[1][0].day_open is None                    # 시가 칸 0 → 없음 처리
