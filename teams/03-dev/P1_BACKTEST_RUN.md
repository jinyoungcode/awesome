# P1 분봉 백테스트 — 대표 PC 실행 절차 (D-063)

> 작성: 프로그램 생성팀(백테스트 담당) · 2026-12-05
> 1년치 분봉은 대표 PC(`%USERPROFILE%\stockking-data`)에만 있습니다. 아래 명령은 **KIS 호출·주문이 전혀 없고**, 데이터 파일을 읽기만 합니다.
> 결과 폴더는 시장 데이터가 아니라 **집계 결과**이지만, 저장소에 커밋하지 말고 총괄에게 파일로 보내 주십시오(`summary_1page.md`, `report.md`, `summary.json`, `trial_log.csv`).

## 0. 준비 (처음 한 번)
```powershell
cd C:\stockking\awesome
git fetch origin
git checkout claude/stock-king-03-backtest      # 총괄이 dev 에 병합한 뒤에는 dev 브랜치 그대로
git pull
$env:PYTHONUTF8 = "1"
$PY = ".\.venv\Scripts\python.exe"
$D  = "$env:USERPROFILE\stockking-data"
& $PY -m pytest tests\test_minute_backtest.py -q        # 20 passed 확인
```
- 추가 설치 없음(표준 라이브러리만).
- 구성종목 파일이 `$D\constituents\kospi200.csv`, `kosdaq150.csv` 에 있으면 시장 구분(슬리피지 대형 0.05% / 그 밖 0.10%)에 씁니다. 없으면 전 종목을 '그 밖'(높은 쪽)으로 계산하고 리포트에 경고를 적습니다.

## 1. 자가 점검 (합성 데이터, 약 20초)
```powershell
& $PY -m stockking.backtest.minute selftest
```
- 임시 폴더에 가짜 분봉을 만들어 전 과정을 돌립니다. 마지막 줄에 `[결과] ...summary_1page.md` 가 나오면 정상입니다(판정 값은 의미 없음).

## 2. 데이터 확인 (수 분, 첫 실행 때 캐시 생성)
```powershell
& $PY -m stockking.backtest.minute scan --data $D
```
- 출력: 기간·거래일 수·종목 수·데이터 해시, 하루 평균 관심 종목 수(기본 / V4), 제외 사유, 지수 대용(069500·229200) 분봉 유무, 읽기 오류 수.
- 캐시: `$D\cache\minute_bt\prepared_<해시>.pkl`. 분봉 파일이 바뀌면(저녁 적재) 해시가 바뀌어 다시 만듭니다. 오래된 캐시는 지워도 됩니다.

## 3. D01 실행 (12/8 저녁, 18:35 evening 작업 뒤)
```powershell
& $PY -m stockking.backtest.minute run --strategy D01 --data $D
```
- 순서: IS 27조합 → 고원 중심 선택 → 선택 조합으로 OOS 1회·전체 기간 → 스트레스(슬리피지 2배·1분 지연·비용 2배·최고 5일 제외) → 보조 비용(D_COMMON 0.10/0.20) → 15만 원 계좌 → V4 축소 유니버스 → 무작위 진입 1,000회 → J1~J12 판정.
- 결과: `$D\backtest_minute\D01_<날짜_시각>\`
  - `summary_1page.md` — 대표용 한 장 요약(판정표 ② 양식)
  - `report.md` — 상세(판정표, 실행별 요약, 상승·하락 구간, T1~T7, 월별, 일별 분포, 무작위 비교, IS 그리드, 가정)
  - `summary.json`, `trades_full_base.csv`, `trades_full_aux.csv`, `daily_full_base.csv`, `monthly_full_base.csv`, `grid_is.csv`
- 누적 시행 기록: `$D\backtest_minute\trial_log.csv` (**지우지 마십시오**, EVALUATION §4-2)
- **OOS 는 이 실행에서 한 번 열립니다.** 같은 데이터로 파라미터를 바꿔 다시 돌리지 않습니다(판정표 §1.5). 재실행이 필요하면(버그 수정 등) 총괄에 먼저 알리고, trial_log 에 그대로 쌓입니다.
- 실행 시간: 1시간 이내 목표. 합성 351종목 × 244일 실측은 아래 §6.

## 4. D02 (12/9), 합산
```powershell
& $PY -m stockking.backtest.minute run --strategy D02 --data $D
# D 합산: 각 전략 결과 폴더의 확정 조합(summary.json)을 그대로 가져와 같은 계좌로 실행
& $PY -m stockking.backtest.minute run --strategy D01,D02 --data $D --fixed-from "$D\backtest_minute\D01_20261208_190000,$D\backtest_minute\D02_20261209_190000"
```
- 폴더 이름은 실제 결과 폴더로 바꿔 넣으십시오. 조합을 직접 주려면 JSON 파일 경로를 `--fixed 조합.json` 으로 줍니다.
- D03 은 신호 함수(`stockking.intraday.strategies`)가 들어오면 연결합니다. 지금 `--strategy D03` 은 안내 메시지를 내고 멈춥니다.

## 5. 선택 옵션
| 옵션 | 뜻 |
|---|---|
| `--workers N` | 병렬 작업자 수(기본 CPU 수, 최대 4). 메모리가 부족하면 2 |
| `--regime-peak 2026-06-15` | 상승/하락 경계일 지정. 기본은 069500 종가 최고일, 없으면 KOSPI200 구성종목 동일가중 대용 지수 최고일 |
| `--no-cache` | 준비 캐시를 무시하고 다시 읽기 |
| `--out 폴더` | 결과 폴더 변경 |

## 6. 실측 (개발 환경, 합성 데이터)
- 351종목 × 244거래일 합성 데이터(관심 종목 하루 15개 꽉 참), 리눅스 4코어, 작업자 4: **D01 전체 40초**
  (데이터 읽기·캐시 약 15초, IS 27조합 + 선택 조합 16회 + 무작위 1,000회 약 23초). 캐시가 있으면 두 번째부터 약 25초.
- 윈도우는 파일 열기가 느려 첫 실행(캐시 생성)이 몇 분 걸릴 수 있습니다. 1시간 목표에는 여유가 큽니다.
- 합성 데이터의 손익 숫자는 의미가 없습니다(가짜 '상승 종목'을 일부러 넣은 데이터).

## 7. 문제가 생기면
- `분봉 폴더가 없습니다` → `$D\clean\minute_kr\date=...` 가 있는지 확인(`--data` 경로).
- 메모리 오류 → `--workers 2` 또는 `--workers 1`.
- 출력 전체를 `run.log` 로 남겨 보내 주십시오: `& $PY -m stockking.backtest.minute run --strategy D01 --data $D *> run.log`
