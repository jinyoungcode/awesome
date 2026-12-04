#Requires -Version 5.1
<#
  나는야 주식왕 — P0 실시간 시세 기록을 Windows 작업 스케줄러에 등록 (주문 없음, 모의 키 시세 수신만)
  배경(12/4): 기록을 Claude 세션의 대기 작업으로 걸어 두면 세션 앱이 재시작될 때 사라져 09:15 에야 시작됨.
  작업 스케줄러에 걸면 세션과 무관하게 평일 08:50 에 시작합니다.

  대표님이 직접 PowerShell 에서 실행하세요(관리자 권한 불필요, 본인 계정·로그인 중일 때만 실행, 비밀번호 저장 없음):
      cd C:\stockking\awesome
      powershell -ExecutionPolicy Bypass -File scripts\register_ws_record_task.ps1            # 등록(이미 있으면 갱신)
      powershell -ExecutionPolicy Bypass -File scripts\register_ws_record_task.ps1 -Remove    # 해제
  확인: 작업 스케줄러 > 작업 스케줄러 라이브러리 > StockKing_ws_record
  기록: var\logs\ws_record_<날짜>.log
  - 주말에는 실행하지 않습니다. 공휴일에는 실행되지만 시세가 없어 빈 기록만 남고 15:40 에 끝납니다.
  - 이 작업은 주문·잔고 조회를 하지 않습니다(웹소켓 시세 구독만).
#>
param(
    [switch]$Remove,
    [string]$At = '08:50',
    [string]$SymbolsFile = "$env:USERPROFILE\stockking-data\watch_p0.txt"
)
$ErrorActionPreference = 'Stop'
$TaskName = 'StockKing_ws_record'
if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "해제했습니다: $TaskName"
    exit 0
}
$RepoRoot = Split-Path -Parent $PSScriptRoot
$vpy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $vpy)) { Write-Host '가상환경이 없습니다. 먼저 scripts\setup_windows.ps1 을 실행하세요.'; exit 2 }
if (-not (Test-Path $SymbolsFile)) { Write-Host "감시 종목 파일이 없습니다: $SymbolsFile"; exit 2 }
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot 'var\logs') | Out-Null

# 실행 명령: 로그를 날짜별 파일로 남기고, live 프로필이 섞이지 않게 STOCKKING_ACCOUNT 를 비운다.
$cmd = "Remove-Item Env:STOCKKING_ACCOUNT -ErrorAction SilentlyContinue; `$env:PYTHONUTF8='1'; " +
       "Set-Location '$RepoRoot'; " +
       "& '$vpy' -m stockking.ops.ws_record --symbols-file '$SymbolsFile' --until 1540 " +
       "*>> ('var\logs\ws_record_' + (Get-Date -Format yyyyMMdd) + '.log')"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command `"$cmd`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 8) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description '나는야 주식왕 P0 실시간 시세 기록(주문 없음). 평일 08:50~15:40.' -Force | Out-Null
$t = Get-ScheduledTask -TaskName $TaskName
Write-Host ("등록 완료: {0} — 평일 {1} 시작, 다음 실행 {2}" -f $TaskName, $At, ((Get-ScheduledTaskInfo $t).NextRunTime))
