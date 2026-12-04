# 대표 PC 매일 작업 — Windows 작업 스케줄러 (대표 결정 12/4)

> 작성: 프로그램 생성팀 / 2026-12-04. 배경: 12/4 아침 작업이 Claude 세션 재시작으로 빠짐(시세 기록 09:15 시작). 이제 매일 작업은 Claude 세션과 무관하게 Windows 가 실행합니다.
> 실계좌 주문은 여전히 잠금(`LIVE_TRADING_APPROVED=False`). 이 작업들은 **모의투자 일정과 시세 기록만** 합니다.

## 1. 작업 목록 (평일)
| 작업 | 시각 | 하는 일 | 실패 시 |
|---|---|---|---|
| `StockKing_morning` | 08:05 | 코드 갱신(`git pull --ff-only`) → 테스트 → 장부 시작점 → 시작 전 점검 → 연결 점검 → S02 제출(오늘 실행할 계획이 있을 때만) | **그 자리에서 중단**(주문 단계까지 가지 않음) |
| `StockKing_intraday_paper` | 08:50 | **모의 단타 러너**(D-064) ~15:40 — 시세 기록을 겸함(원문·분봉 같은 곳). 12/7 부터 `StockKing_ws` 대신 | 러너 오류 시 그날 신규 진입만 중단(fail-closed), 기록은 계속 |
| `StockKing_cancel` | 15:15 | S02 지정가 잔량 취소(모의). 실전 sweep 은 **승인 뒤에만**(지금은 비활성) | 경보 |
| `StockKing_close` | 15:45 | 체결 반영 → 장부·잔고 대사 → 주문 대사 → 신호 일치 → 점검표 | 한 단계가 실패해도 나머지 계속 |
| `StockKing_evening` | 18:35 | 자료 워크트리 갱신 → 당일 분봉 → 실시간 분봉 대조 → **다음 거래일 단타 후보** → S02 입력 → 일봉 점검 → 다음 거래일 계획 | 입력·계획 실패 시 중단(계획 파일 안 바뀜) |

모든 작업 공통:
- **휴장일**이면 아무것도 하지 않고 끝납니다. 휴장일 목록은 프로그램에 2027-01-01 까지 들어 있고, 자료팀이 `%USERPROFILE%\stockking-data\calendar\kr_holidays.txt`(한 줄에 `YYYY-MM-DD`)를 두면 그것도 씁니다. 2027-02 부터는 이 파일이 있어야 합니다(없으면 로그에 경고).
- **중복 실행 방지**: 같은 작업이 이미 돌고 있으면 건너뜁니다(종료코드 3).
- **늦게 깨어났을 때**: PC 가 꺼져 있다가 늦게 실행되면, 마감 시각(morning 08:45, ws 15:30, cancel 15:25, close 23:00, evening 23:30)을 넘긴 작업은 하지 않고 경보를 남깁니다. 예를 들어 10시에 켜져도 아침 주문을 늦게 내지 않습니다.
- **로그**: `%USERPROFILE%\stockking-data\ops_log\<날짜>_<작업>.log`
- **경보**: 실패하면 `ops_log\ALERT_<날짜>_<작업>.txt`. 텔레그램은 알림 모듈 구현 뒤 자동으로 연결됩니다.
- **종료코드**: 0 정상·휴장·이미 완료, 1 실패(경보), 3 이미 실행 중.
- **하루 한 번**: 정상 완료하면 `ops_log\DONE_<날짜>_<작업>` 을 남기고, 같은 날 다시 실행하면 아무것도 하지 않습니다(`--force` 로만). 실패한 작업은 다시 실행할 수 있습니다.
- **대신 실행(PC 세션)**: 작업 시각 뒤 로그가 없으면 `python -m stockking.ops.scheduler run <작업>` 으로 대신 돌려도 됩니다. 실행 중이면 잠금(종료코드 3), 이미 끝났으면 DONE 표시로 막힙니다. 마감 시각이 지났으면 실행하지 않고 경보만 남깁니다.

## 2. 등록 (대표님이 직접, 5분)
PowerShell(관리자 아님)에서:
```powershell
cd C:\stockking\awesome
& "C:\Program Files\Git\cmd\git.exe" pull
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -WhatIf
```
▶ `[미리보기] StockKing_morning 평일 08:05 …` 5줄이 나오면 내용을 확인한 뒤 등록:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1
```
▶ `등록: StockKing_morning 평일 08:05 다음 실행 …` 5줄과 `완료.`
- 등록 방식: 현재 사용자 계정, **사용자가 로그온할 때만 실행**(비밀번호를 Windows 에 저장하지 않음), **절전 중이면 깨워서 실행**.
- 그래서 PC 는 **켜져 있고(절전 가능) 로그인 상태**여야 합니다. 로그아웃·재부팅 후 로그인하지 않으면 실행되지 않습니다.
- 12/4 안내했던 `StockKing_ws_record` 작업이 있으면 자동으로 정리합니다.

### 2.1 로그인하지 않아도 돌게(S4U) — 선택
PC 가 켜져 있기만 하면(로그아웃·재부팅 후 로그인 안 해도) 돌게 하려면 `-S4U` 를 붙여 다시 등록합니다. 비밀번호는 여전히 저장하지 않습니다.
```powershell
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -S4U -WhatIf
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -S4U
```
- `액세스가 거부되었습니다` 가 나오면 **관리자 PowerShell**(시작 메뉴 → PowerShell 우클릭 → 관리자 권한으로 실행)에서 같은 명령을 실행하세요.
- 등록 뒤 작업 스케줄러에서 작업 하나를 우클릭 → **실행** 해 보고, 결과가 `0x0` 인지 확인합니다. `0x80070569`(요청한 로그온 유형 권한 없음)이면 이 계정에 '일괄 작업으로 로그온' 권한이 없는 것 → `-S4U` 없이 다시 등록(로그인 필요 방식)하세요.
- S4U 로 돌 때 되는 것·안 되는 것(코드 확인 12/4):
  | 항목 | S4U |
  |---|---|
  | KIS REST·웹소켓(인터넷) | 됨 — 일반 TCP 접속 |
  | `%APPDATA%\stockking\secrets.env` 읽기, 토큰 캐시 쓰기 | 됨 — 파일 권한이 본인 계정. `APPDATA` 가 비면 `run_task.ps1` 이 `%USERPROFILE%\AppData\Roaming` 으로 채움 |
  | `%USERPROFILE%\stockking-data` 쓰기 | 됨 |
  | `git pull`(자격 증명 없이 받는 저장소) | 됨. 자격 증명 관리자에 저장된 git 로그인이 필요한 저장소는 **안 됨**(S4U 는 Windows 자격 증명·DPAPI 를 못 씀) |
  | DPAPI·자격 증명 관리자 사용 코드 | 없음(우리 코드·자료팀 수집기 모두 키는 파일로만 읽음) |
  | 네트워크 공유 폴더 | 안 됨(쓰지 않음) |
  | 화면 창 | 안 보임(원래 숨김 실행) |

## 3. 하루 확인 방법
```powershell
Get-ChildItem "$env:USERPROFILE\stockking-data\ops_log\ALERT_*"          # 없으면 정상
Get-Content "$env:USERPROFILE\stockking-data\ops_log\$(Get-Date -Format yyyyMMdd)_morning.log" -Tail 20
```
미리보기만(아무것도 실행 안 함): `powershell -ExecutionPolicy Bypass -File scripts\scheduler\run_task.ps1 -Job evening -WhatIf`
지금 한 번 실행: 작업 스케줄러 > StockKing > 작업 우클릭 > 실행 (또는 `-WhatIf` 없이 위 명령).
휴장일 확인: `.\.venv\Scripts\python.exe -m stockking.ops.scheduler trading-day 2026-12-25`

## 4. 해제
```powershell
powershell -ExecutionPolicy Bypass -File scripts\scheduler\unregister_tasks.ps1 -WhatIf
powershell -ExecutionPolicy Bypass -File scripts\scheduler\unregister_tasks.ps1
```
기록·장부 파일은 지우지 않습니다.

## 5. 환경 (run_task.ps1 이 비어 있을 때만 채움)
| 항목 | 값 |
|---|---|
| git | `C:\Program Files\Git\cmd\git.exe` (`STOCKKING_GIT`) |
| python | `.venv\Scripts\python.exe`, `PYTHONUTF8=1` |
| `STOCKKING_SECRETS_FILE` | `%APPDATA%\stockking\secrets.env` |
| `STOCKKING_DATA_DIR` | `%USERPROFILE%\stockking-data` |
| `STOCKKING_OPERATING_CAPITAL` | `auto` |
| `STOCKKING_AUTO_CAPITAL_FILE` | 메인 저장소 `var\operating_capital.json` 절대 경로(자료팀 s02-inputs 가 awesome-data 에서 돌아도 같은 운용 금액을 쓰게, 12/4 수정) |
| 자료 수집 호출 간격 | minute·s02-inputs 에 `--date <오늘> --interval 0.5` (`STOCKKING_COLLECT_INTERVAL` 로 변경) |
| `STOCKKING_ACCOUNT` | 항상 지움(모의 일정 — live 가 섞이지 않게) |
| 자료 워크트리 | `C:\stockking\awesome-data` (evening 이 `origin/claude/stock-king-02-data` 로 갱신, `STOCKKING_DATA_WORKTREE` 로 바꿀 수 있음) |
| 구성종목 | `stockking-data\constituents\kospi200.csv`·`kosdaq150.csv` |
| 시세 기록 종목 | `stockking-data\watch_p0.txt` |
| S02 입력 | `stockking-data\s02_inputs\<날짜>` → 계획 `var\s02\last_plan.json`(실행일 = 다음 거래일) |

## 6. 안전 장치
- 실계좌 단계는 이 실행기가 직접 하지 않습니다. 실전 L_TECH 가 승인되면 cancel 작업에 sweep 을 붙이되, `LIVE_TRADING_APPROVED=True` **그리고** `run_approval --check` 통과일 때만 실행합니다(D-057·D-060).
- 실전 키 REST 백필은 장 마감 뒤에만(LIVE_SETUP §5) — evening 작업은 모의 키만 씁니다.
- 아침 작업은 테스트가 실패하면 주문 단계 전에 멈춥니다.
- 코드: `src/stockking/ops/scheduler.py`, `scripts/scheduler/*.ps1`, 테스트 `tests/test_scheduler.py`(실제 명령 실행 없음, 순서·중단·잠금·휴장·늦은 시작·경보 확인).

## 7. 열린 항목
- 15:15 모의 잔량 취소는 총괄 목록에 없었지만 기존 모의 일정(paper_day `cancel`)에 있어 넣었습니다. 빼려면 알려 주세요.
- bars-audit 는 직전 입력 폴더의 bars.csv 와 비교 + 당일 분봉 대조로 돌립니다. 자료팀 기준이 다르면 알려 주세요.
- 이 PC 의 Windows 에서 실제 등록·실행은 아직 확인 전입니다(이 저장소 테스트는 Linux 에서 실행). 첫 등록 뒤 `-WhatIf` 결과와 저녁 evening 로그를 보내 주세요.

## 8. 12/7 모의 단타 전환 (D-064) — 대표님 다시 등록
`StockKing_ws`(시세 기록 전용)를 `StockKing_intraday_paper`(모의 단타 + 시세 기록)로 바꿉니다. 같은 앱키로 웹소켓 2개를 동시에 열지 않기 위해서입니다.
```powershell
cd C:\stockking\awesome
& "C:\Program Files\Git\cmd\git.exe" pull
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -S4U -WhatIf
powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -S4U
```
▶ `등록: StockKing_intraday_paper 평일 08:50 …` 와 `정리: StockKing_ws …` 가 나오면 됩니다(12/4 에 S4U 로 등록했으므로 `-S4U` 를 꼭 붙여 주세요).
- 수동으로 ws 만 끄려면: `Disable-ScheduledTask -TaskPath '\StockKing\' -TaskName StockKing_ws`
- 단타를 멈추고 기록만 하려면: `var\intraday\strategies_enabled.json` 에서 모든 전략을 `false` 로(러너는 기록만 함). 완전히 끄려면 `Disable-ScheduledTask -TaskPath '\StockKing\' -TaskName StockKing_intraday_paper` 후 `Enable-ScheduledTask … StockKing_ws`.
- 첫날(12/7) 후보 파일이 없으면 러너가 08:50 에 직접 만듭니다(REST 분봉 20일 읽기, 1~2분).
