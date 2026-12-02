# 실계좌(live) 키 준비와 연결 확인(읽기 전용) — 대표 PC (D-057·D-059)

> 작성: 프로그램 생성팀 / 2026-12-02. 실계좌 **주문은 여전히 잠금**입니다(`LIVE_TRADING_APPROVED=False`). 이 절차로 하는 일은 **조회 2건**(잔고·예수금 1회, 시세 1회)뿐입니다. 주문·정정·취소 TR 은 프로그램이 **증권사로 보내기 전에** 거부합니다.
> 이 확인을 통과하면 별도 '연결' 작업 없이 T0 준비가 된 것으로 봅니다(총괄 12/2).

## 1. 키 파일 만들기 (5분)
실전 키는 모의 키와 **다른 파일**에 둡니다(D-049). 모의 키(`KIS_PAPER_*`)를 이 파일에 넣으면 프로그램이 실행을 거부합니다.
```powershell
New-Item -ItemType Directory -Force "$env:APPDATA\stockking\live" | Out-Null
notepad "$env:APPDATA\stockking\live\secrets.env"
```
메모장에 네 줄을 넣고 저장합니다(따옴표·띄어쓰기 없이, 값은 한투 앱·KIS Developers 에서 확인):
```
KIS_LIVE_APP_KEY=실전_앱키
KIS_LIVE_APP_SECRET=실전_앱시크릿
KIS_LIVE_ACCOUNT_NO=계좌번호_앞_8자리
KIS_LIVE_ACCOUNT_PRODUCT=01
```
- 계좌번호가 `12345678-01` 이면 앞 8자리 `12345678`, 상품코드 `01`(종합) 입니다.
- 앱키는 **T0 에 쓸 바로 그 계좌**(D-059, 지금 쓰시는 한투 실계좌)에서 발급한 것이어야 합니다.

권한 잠그기(본인만 읽기·쓰기):
```powershell
icacls "$env:APPDATA\stockking\live\secrets.env" /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
```
▶ `처리된 파일: 1`. 확인: `icacls "$env:APPDATA\stockking\live\secrets.env"` 결과에 본인 계정 한 줄만 보여야 합니다.

> **채팅·문서·스크린샷에 키·계좌번호를 붙여 넣지 마세요.** 문제가 있으면 오류 문구만 알려 주세요.

## 2. 시세 전용 키 파일(`secrets_live_quotes.env`)과 같은 키를 써도 되나요?
**됩니다.** 한투 앱키는 계좌 단위로 발급되고, 같은 키로 시세 조회와(나중의) 주문을 모두 할 수 있습니다. 다만 세 가지를 알아 두세요.
1. **키가 두 파일에 있게 됩니다.** 두 파일 모두 위 `icacls` 로 본인만 읽게 잠가 두세요(시세 전용 파일은 이미 (R) 로 잠겨 있음).
2. **접근 토큰 발급 제한(1분에 1번 수준).** 자료팀 시세 수집과 이 확인 명령은 토큰을 따로 저장합니다(이 명령은 `%APPDATA%\stockking\live\kis_token.json`). 두 프로그램을 **같은 1분 안에 처음 실행**하면 한쪽이 '1분 후 다시 실행' 안내로 멈출 수 있습니다. 그때는 1분 뒤 다시 실행하면 됩니다.
3. **키를 바꿀 때(재발급)는 두 파일을 함께 고쳐야 합니다.** 한쪽만 바꾸면 다른 쪽이 인증 오류를 냅니다.
→ 나중에 실전 주문이 시작되면 시세·주문 키를 나눠 쓰는 것이 더 안전합니다. 한투에서 같은 계좌로 앱키를 하나 더 발급할 수 있는지는 대표님 확인이 필요합니다. T0 준비 단계에서는 같은 키로 충분합니다.

## 3. 연결 확인 (읽기 전용, 1분)
**새 PowerShell 창**에서 실행합니다. `STOCKKING_ACCOUNT` 는 그 창에서만 적용됩니다. 모의 일정용 창에는 넣지 마세요.
```powershell
cd C:\stockking\awesome
git pull
$env:STOCKKING_ACCOUNT = "live"
.\.venv\Scripts\python.exe -m stockking.ops.connect_check --live --readonly
```
▶ 정상:
```
  [PASS] 1. live 키 파일 읽기 — 계좌 ****1234-01
  [PASS] 2. 잔고·예수금 조회(앱키·계좌 일치) — 예수금 N원 · D+2 N원 · 보유 N종목
  [PASS] 3. 시세 1회 — 005930 현재가 N원
== 실계좌 연결 확인(읽기 전용): 통과 (3/3) ==
```
- 종목명·수량·평가액은 출력하지 않습니다(보유 종목 **수**만). 계좌번호는 끝 4자리만 보입니다.
- 끝나면 창을 닫으세요(다른 작업에 `live` 설정이 남지 않게).

| 결과 | 원인·조치 |
|---|---|
| `1. live 키 파일 읽기 FAIL` — 비밀값 없음 | §1 파일 위치·키 이름 확인 |
| `… 다른 계좌 키 KIS_PAPER_… 가 있습니다` | live 파일에서 모의 키 줄을 지우세요 |
| `2. … FAIL` — INVALID / 계좌 관련 오류 | 앱키가 이 계좌에서 발급됐는지, 계좌번호 8자리·상품코드 확인 |
| `1분 후 다시 실행` | 토큰 발급 제한 — 1분 뒤 다시 |
| `0. live 프로필 FAIL` | `$env:STOCKKING_ACCOUNT = "live"` 를 먼저 입력 |

## 4. 이 명령이 하지 않는 것 (안전 장치)
| 장치 | 위치 | 테스트 |
|---|---|---|
| live 프로필 프로세스에서만 생성, 모의 클라이언트와 섞이지 않음 | `KisLiveReadOnlyClient.__init__`, D-049 | `test_refused_outside_live_profile` |
| 허용 TR 은 잔고 `TTTC8434R`·현재가 `FHKST01010100` 두 개뿐. 그 밖 TR 은 **토큰 발급 전에** 거부 | `_headers`·`_call` 허용 목록 | `test_orders_and_unlisted_trs_refused_before_sending` (전송 0건 확인) |
| 주문·정정·취소 메서드는 항상 거부, `is_paper=False` 라 OrderRouter 연결도 거부 | `place_order`·`cancel_order` | 같음 |
| `--live` 는 `--readonly` 와만, 주문·운용 금액 옵션과 같이 못 씀 | `connect_check` | `test_connect_check_live_requires_readonly` |
| 실계좌 테스트는 가짜 통신으로만(실전 도메인 접속 테스트 없음) | `tests/test_live_readonly.py` | — |
