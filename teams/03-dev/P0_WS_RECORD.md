# P0 실시간 시세 '기록만' 실행 절차 (12/3~, 대표 PC) — D-054·D-057

> 주문 없음 · 계좌 잠금 안 잡음 · 모의 웹소켓만(`ws://ops.koreainvestment.com:31000`). S02·점검 주문·마감 명령과 **동시에** 돌려도 됩니다.
> 설계: `INTRADAY_DAYTRADING_DESIGN.md` §8.1~8.3 · 대조: 자료팀 `collect.py minute-reconcile`

## 0. 한 번만: 설치 (버전·해시 고정)
```powershell
cd C:\stockking\awesome
git pull
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-intraday.txt
.\.venv\Scripts\python.exe -c "import websockets; print(websockets.__version__)"     # 13.1
.\.venv\Scripts\python.exe -m pytest -q                                              # failed 없어야 함
```
- 해시는 PyPI 의 websockets 13.1 Windows(cp311~cp313)·Linux·소스 파일입니다. 다른 파일이 내려오면 pip 가 설치를 거부합니다.
- 설치하지 않아도 기존 명령(S02·장부 등)은 그대로 동작합니다. 시세 기록만 이 패키지를 씁니다.

## 1. 감시 종목 파일
한 줄에 종목코드 하나(첫 칸만 읽음)입니다. 처음 며칠은 아래 20종목(유동성 상위 대형주)으로 시작하고, 이후 자료팀·매매팀 후보로 바꿉니다.
```powershell
$W = "$env:USERPROFILE\stockking-data\watch_p0.txt"
"005930`n000660`n373220`n207940`n005380`n000270`n068270`n035420`n105560`n055550`n012330`n005490`n035720`n051910`n006400`n028260`n003670`n066570`n096770`n032830" | Set-Content -Encoding utf8 $W
```

## 2. 12/3 08:40 — 구독 상한 실측 (1회, 1~2분)
42종목 이상인 파일이 필요합니다. 자료팀 적재 종목 목록을 씁니다.
```powershell
.\.venv\Scripts\python.exe -m stockking.ops.ws_record --measure-subscribe-limit --symbols-file "$env:USERPROFILE\stockking-data\registry\kr_symbols.txt"
```
▶ `1종목 / 20종목 / 41종목 / 42종목: 구독 성공 N · 실패 M …` 과 결과 파일 `reports\ws_subscribe_limit_20261203.json`. 이 결과를 자료팀·프로그램팀에 보내 주세요.
- 장 시작 전이라 시세 수신 종목 수는 0일 수 있습니다. 판정 기준은 구독 응답(성공·실패)입니다.

## 3. 08:55 — 기록 시작 (새 PowerShell 창, 15:40 자동 종료)
```powershell
cd C:\stockking\awesome
.\.venv\Scripts\python.exe -m stockking.ops.ws_record --symbols-file "$env:USERPROFILE\stockking-data\watch_p0.txt" --until 1540
```
▶ `시세 기록 시작: 20종목, 15:40 까지`. 창을 닫지 말고 둡니다. 끊기면 1→2→4…30초 간격으로 스스로 재접속하고, 끊긴 분은 채우지 않습니다.
- 끝나면 JSON 요약(ticks, connects, disconnects, subscribe_ok, subscribe_fail)이 나옵니다. 이 요약을 보고해 주세요.
- 중간에 멈추려면 Ctrl+C 를 누릅니다. 그때까지의 기록은 저장됩니다.

## 4. 15:45 이후 — 자료팀 대조 (평소 마감 명령 뒤)
자료팀 안내대로(자료팀 브랜치의 `collect.py`) 실행합니다: ① `collect.py minute`(REST 분봉 적재) → ② `collect.py minute-reconcile --date 2026-12-03`(KIS 호출 없음).
▶ `…\clean\minute_kr_rt\date=2026-12-03\_reconcile.json`(일치율, rt 누락·초과, OHLC·거래량 차이)

## 5. 기록 위치 (자료팀 폴더와 분리)
| 무엇 | 경로(`%USERPROFILE%\stockking-data\…`) |
|---|---|
| 실시간 1분봉 | `clean\minute_kr_rt\date=YYYY-MM-DD\<종목>.csv.gz`. 필드는 `date,symbol,time,open,high,low,close,volume,cum_value`, time 은 구간 시작이고 동시호가는 `15:32:00` 한 행입니다 |
| 수신 원문 | `raw\kis_ws_kr\date=YYYY-MM-DD\<시각>.jsonl.gz`. 시세 원문·연결/해제·구독 응답이 들어 있고, 접속키는 기록하지 않습니다 |
| 구독 상한 실측 | `reports\ws_subscribe_limit_YYYYMMDD.json` |

## 6. 문제가 생기면
| 증상 | 조치 |
|---|---|
| `websockets 가 설치돼 있지 않습니다` | §0 설치 명령 |
| `웹소켓 접속키 발급 실패` | 모의 키 파일 확인(`notepad "$env:APPDATA\stockking\secrets.env"`). 1분 뒤 다시 실행 |
| `접속 실패` 가 계속 반복됨 | 모의 서버 점검 시간일 수 있습니다. 출력 문구를 그대로 보내 주세요 |
| `subscribe_fail` 에 종목이 있음 | 응답 문구(예: MAX SUBSCRIBE OVER)를 보내 주세요. 감시 종목 수를 줄입니다 |

## 자동 시작(작업 스케줄러) — 12/4 늦은 시작 대응
12/4 기록이 09:15 에 시작됐습니다. 대표PC 세션 앱이 재시작되면서 세션이 걸어 둔 대기 작업(08:55)이 사라졌기 때문입니다. 세션과 무관하게 돌도록 Windows 작업 스케줄러에 걸 수 있습니다(대표님이 직접 실행, 주문 없음):
```powershell
cd C:\stockking\awesome
git pull
powershell -ExecutionPolicy Bypass -File scripts\register_ws_record_task.ps1
```
▶ `등록 완료: StockKing_ws_record — 평일 08:50 시작, 다음 실행 …`. 해제는 `-Remove`. 로그 `var\logs\ws_record_<날짜>.log`.
- 본인 계정으로 로그인해 있을 때만 실행(비밀번호 저장 없음). PC 가 켜져 있고 로그인 상태면 됩니다.
- 주문·계좌 조회 작업(paper_day 단계)은 여기 넣지 않습니다 — 지금처럼 확인하며 실행.
